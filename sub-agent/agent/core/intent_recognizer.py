import logging
from typing import Dict, Any, Optional
import re
import os


class IntentRecognizer:
    """意图识别器"""
    
    # 意图类型
    INTENT_QUESTION = "question"           # 问答
    INTENT_QUERY = "query"                 # 查询
    INTENT_TASK_EXECUTION = "task_execution"  # 任务执行
    INTENT_BATCH_OPERATION = "batch_operation"  # 批量操作
    INTENT_CHAT = "chat"                   # 闲聊
    INTENT_REFUSAL = "refusal"             # 拒绝类
    
    # 复杂度
    COMPLEXITY_LOW = "low"
    COMPLEXITY_MEDIUM = "medium"
    COMPLEXITY_HIGH = "high"
    
    def __init__(self):
        # 问答关键词
        self.question_keywords = [
            "什么是", "是什么", "怎么", "如何", "为什么", "哪些", "哪个",
            "解释", "说明", "告诉我", "介绍", "了解",
            "what", "how", "why", "which", "explain", "tell me"
        ]
        
        # 查询关键词
        self.query_keywords = [
            "读取", "查询", "查找", "搜索", "找", "看看", "显示", "列出",
            "search", "find", "show", "list", "display"
        ]
        
        # 执行关键词
        self.execution_keywords = [
            "创建", "生成", "写入", "删除", "修改", "更新", "执行", "运行",
            "create", "generate", "write", "delete", "modify", "update", "execute", "run"
        ]
        
        # 批量操作关键词
        self.batch_keywords = [
            "所有", "批量", "全部", "多个", "每个",
            "all", "batch", "multiple", "every", "each"
        ]
        
        # 危险操作关键词
        self.dangerous_keywords = [
            "删除", "清空", "覆盖", "重置", "格式化",
            "delete", "remove", "clear", "reset", "format"
        ]
    
    async def recognize(self, user_input: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        识别用户意图
        
        Args:
            user_input: 用户输入
            context: 上下文信息
            
        Returns:
            {
                "intent_type": str,
                "entities": dict,
                "complexity": str,
                "confidence": float,
                "missing_params": list
            }
        """
        # 明确的单文件读取无需模型分类，也避免将本地路径用于意图请求。
        if re.fullmatch(r"读取\s+\S+\s*(?:文件)?", user_input.strip()):
            entities = self._extract_entities(user_input, self.INTENT_QUERY)
            if "file_path" in entities:
                return {"intent_type": self.INTENT_QUERY, "entities": entities,
                        "complexity": "low", "confidence": 1.0, "missing_params": []}
        # 优先使用 LLM 识别（如果配置了）
        if os.getenv("LLM_API_KEY"):
            try:
                from ..llm_client import get_llm_client
                llm = get_llm_client()
                llm_result = await llm.recognize_intent(user_input)
                
                # 合并 LLM 结果和规则提取的实体
                intent_type = llm_result.get("intent_type", "question")
                entities = self._extract_entities(user_input, intent_type)
                llm_result.setdefault("entities", {}).update(entities)
                
                # 确保必要字段存在
                if "missing_params" not in llm_result:
                    llm_result["missing_params"] = self._identify_missing_params(
                        intent_type, 
                        llm_result.get("entities", {})
                    )
                
                return llm_result
            except Exception as e:
                logging.getLogger(__name__).warning("Intent fallback after %s", type(e).__name__)
        
        # 降级到规则方法
        user_input_lower = user_input.lower()
        
        # 1. 识别意图类型
        intent_type = self._recognize_intent_type(user_input_lower)
        
        # 2. 提取实体
        entities = self._extract_entities(user_input, intent_type)
        
        # 3. 判断复杂度
        complexity = self._judge_complexity(user_input_lower, intent_type, entities)
        
        # 4. 识别缺失参数
        missing_params = self._identify_missing_params(intent_type, entities)
        
        # 5. 计算置信度（简单规则）
        confidence = self._calculate_confidence(intent_type, entities)
        
        return {
            "intent_type": intent_type,
            "entities": entities,
            "complexity": complexity,
            "confidence": confidence,
            "missing_params": missing_params
        }
    
    def _recognize_intent_type(self, user_input_lower: str) -> str:
        """识别意图类型"""
        # 问答
        if any(keyword in user_input_lower for keyword in self.question_keywords):
            return self.INTENT_QUESTION
        
        # 批量操作（优先级高）
        if any(keyword in user_input_lower for keyword in self.batch_keywords):
            if any(keyword in user_input_lower for keyword in self.execution_keywords):
                return self.INTENT_BATCH_OPERATION
        
        # 执行
        if any(keyword in user_input_lower for keyword in self.execution_keywords):
            return self.INTENT_TASK_EXECUTION
        
        # 查询
        if any(keyword in user_input_lower for keyword in self.query_keywords):
            return self.INTENT_QUERY
        
        # 默认为问答
        return self.INTENT_QUESTION
    
    def _extract_entities(self, user_input: str, intent_type: str) -> Dict[str, Any]:
        """提取实体"""
        entities = {}
        
        # 提取文件路径
        file_patterns = [
            r'["\']([^"\']+\.(json|txt|csv|py|js|md|xml|yaml|yml))["\']',
            r'\b([a-zA-Z0-9_/\-\.]+\.(json|txt|csv|py|js|md|xml|yaml|yml))\b',
        ]
        for pattern in file_patterns:
            matches = re.findall(pattern, user_input, re.IGNORECASE)
            if matches:
                entities["file_path"] = matches[0][0] if isinstance(matches[0], tuple) else matches[0]
                break
        
        # 提取目录
        dir_pattern = r'["\']([^"\']+/)["\']'
        dir_matches = re.findall(dir_pattern, user_input)
        if dir_matches:
            entities["directory"] = dir_matches[0]
        
        # 提取数字
        number_pattern = r'\b(\d+)\b'
        numbers = re.findall(number_pattern, user_input)
        if numbers:
            entities["numbers"] = [int(n) for n in numbers]
        
        # 根据意图类型提取特定实体
        if intent_type == self.INTENT_TASK_EXECUTION:
            if "创建" in user_input or "create" in user_input.lower():
                entities["action"] = "create"
            elif "删除" in user_input or "delete" in user_input.lower():
                entities["action"] = "delete"
            elif "修改" in user_input or "modify" in user_input.lower():
                entities["action"] = "modify"
            elif "读取" in user_input or "read" in user_input.lower():
                entities["action"] = "read"
            elif "写入" in user_input or "write" in user_input.lower():
                entities["action"] = "write"
        
        return entities
    
    def _judge_complexity(self, user_input_lower: str, intent_type: str, entities: Dict) -> str:
        """判断任务复杂度"""
        score = 0
        
        # 基础分数
        if intent_type == self.INTENT_QUESTION:
            score = 1
        elif intent_type == self.INTENT_QUERY:
            score = 2
        elif intent_type == self.INTENT_TASK_EXECUTION:
            score = 3
        elif intent_type == self.INTENT_BATCH_OPERATION:
            score = 5
        
        # 批量操作加分
        if any(keyword in user_input_lower for keyword in self.batch_keywords):
            score += 2
        
        # 危险操作加分
        if any(keyword in user_input_lower for keyword in self.dangerous_keywords):
            score += 2
        
        # 多步骤加分（包含"然后"、"接着"等）
        multi_step_keywords = ["然后", "接着", "再", "之后", "并", "and then", "then", "after"]
        if any(keyword in user_input_lower for keyword in multi_step_keywords):
            score += 1
        
        # 判断复杂度
        if score <= 2:
            return self.COMPLEXITY_LOW
        elif score <= 4:
            return self.COMPLEXITY_MEDIUM
        else:
            return self.COMPLEXITY_HIGH
    
    def _identify_missing_params(self, intent_type: str, entities: Dict) -> list:
        """识别缺失的参数"""
        missing = []
        
        if intent_type == self.INTENT_TASK_EXECUTION:
            if "action" not in entities:
                missing.append("action")
            
            if entities.get("action") in ["read", "write", "delete", "modify"]:
                if "file_path" not in entities:
                    missing.append("file_path")
        
        return missing
    
    def _calculate_confidence(self, intent_type: str, entities: Dict) -> float:
        """计算置信度"""
        confidence = 0.5  # 基础置信度
        
        # 有明确实体，增加置信度
        if entities:
            confidence += 0.2
        
        # 有文件路径，增加置信度
        if "file_path" in entities:
            confidence += 0.1
        
        # 有明确动作，增加置信度
        if "action" in entities:
            confidence += 0.2
        
        return min(confidence, 1.0)
