"""
增强的任务规划器 - 支持 ReAct 和 PER 模式
"""

import uuid
import os
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime

from ..models import Task, Plan, TaskStatus, RiskLevel, ExecutionStrategy


class TaskPlanner:
    """
    任务规划器 - PER 架构的 Plan 阶段
    
    职责：
    1. 分析用户意图，拆解为子任务
    2. 识别任务依赖关系
    3. 评估风险等级
    4. 选择执行策略（串行/并行）
    5. 支持 ReAct 思维链（Thought）生成
    """
    
    def __init__(self):
        self.planning_history: List[Dict[str, Any]] = []
    
    async def create_plan(
        self,
        session_id: str,
        user_input: str,
        intent: Dict[str, Any],
        mode: str,
        context: Optional[Dict[str, Any]] = None
    ) -> Plan:
        """
        创建执行计划
        
        Args:
            session_id: 会话ID
            user_input: 用户输入
            intent: 意图识别结果
            mode: 工作模式
            context: 上下文信息（用于重规划）
            
        Returns:
            Plan 对象
        """
        plan_id = f"plan_{uuid.uuid4().hex[:8]}"
        
        # 将 user_input 添加到 intent 中
        intent["user_input"] = user_input
        
        # 生成 Thought（思考过程）
        thought = self._generate_thought(user_input, intent, context)
        
        # 根据意图生成任务列表
        tasks = await self._generate_tasks(session_id, intent, context)
        
        # 分析风险
        risks = self._analyze_risks(tasks)
        
        # 预估执行时间
        estimated_duration = self._estimate_duration(tasks)
        
        # 确定执行策略
        execution_strategy = self._determine_strategy(tasks, intent)
        
        plan = Plan(
            plan_id=plan_id,
            session_id=session_id,
            goal=user_input,
            tasks=tasks,
            execution_strategy=execution_strategy,
            risks=risks,
            estimated_duration=estimated_duration
        )
        
        # 记录规划历史
        self.planning_history.append({
            "plan_id": plan_id,
            "thought": thought,
            "tasks_count": len(tasks),
            "timestamp": datetime.utcnow().isoformat()
        })
        
        return plan
    
    def _generate_thought(
        self,
        user_input: str,
        intent: Dict[str, Any],
        context: Optional[Dict[str, Any]]
    ) -> str:
        """
        生成思考过程（ReAct 的 Thought）
        
        这是 ReAct 架构的核心：在采取行动前，先思考为什么要这么做
        """
        intent_type = intent.get("intent_type", "unknown")
        entities = intent.get("entities", {})
        
        thoughts = [f"用户请求：{user_input}"]
        
        # 根据意图类型生成思考
        if intent_type == "query":
            thoughts.append("这是一个查询请求，需要实时搜索信息")
            if "query" in entities:
                thoughts.append(f"查询关键词：{entities['query']}")
        elif intent_type == "question":
            thoughts.append("这是一个问题，需要理解并提供答案")
            if "file_path" in entities:
                thoughts.append(f"涉及文件：{entities['file_path']}")
        elif intent_type == "task_execution":
            thoughts.append("这是一个任务执行请求，需要调用工具")
            if "action" in entities:
                thoughts.append(f"操作类型：{entities['action']}")
        elif intent_type == "batch_operation":
            thoughts.append("这是一个批量操作，需要多步骤处理")
        
        # 如果有上下文（重规划场景）
        if context:
            thoughts.append(f"这是重新规划（基于之前的执行结果）")
            if context.get("failed_tasks"):
                thoughts.append(f"上次失败任务数：{len(context['failed_tasks'])}")
        
        return " | ".join(thoughts)
    
    async def _generate_tasks(
        self,
        session_id: str,
        intent: Dict[str, Any],
        context: Optional[Dict[str, Any]]
    ) -> List[Task]:
        """
        生成任务列表
        
        优先使用 LLM 生成，降级到规则方法
        """
        user_input = intent.get("user_input", "")
        
        # 快速路径：当前目录查询
        if not intent.get("entities", {}).get("file_path") and any(
            term in user_input.lower() for term in (
                "当前目录", "当前项目", "这个项目", "项目结构", "文件列表",
                "workspace", "repository", "this project",
            )
        ):
            return [Task(
                task_id="task_1",
                session_id=session_id,
                description="列出当前工作目录",
                tool="bash",
                params={"command": "ls -la"},
                risk_level=RiskLevel.LOW,
            )]
        
        # 优先使用 LLM 生成任务
        if os.getenv("LLM_API_KEY"):
            try:
                from ..llm_client import get_llm_client
                
                # 获取可用工具列表
                available_tools = [
                    {"name": "read", "description": "读取文件内容"},
                    {"name": "write", "description": "写入文件"},
                    {"name": "web-search", "description": "网络搜索"},
                    {"name": "tool-search", "description": "搜索工具"},
                    {"name": "bash", "description": "执行 shell 命令"},
                    {"name": "execute", "description": "执行代码"}
                ]
                
                llm = get_llm_client()
                
                # 增强提示：包含上下文
                enhanced_intent = intent.copy()
                if context:
                    enhanced_intent["context"] = context
                
                llm_tasks = await llm.generate_plan(user_input, enhanced_intent, available_tools)
                
                # 特殊处理：实时查询强制使用 web-search
                if any(term in user_input.lower() for term in (
                    "今日", "实时", "最新", "当前价格", "行情", "金价", "黄金价格",
                    "today", "latest", "current price"
                )) and not any(task.get("tool") == "web-search" for task in llm_tasks):
                    llm_tasks = [{
                        "description": "实时搜索用户请求",
                        "tool": "web-search",
                        "params": {"query": user_input, "max_results": 5},
                        "dependencies": []
                    }]
                
                # 转换为 Task 对象
                tasks = []
                for i, task_data in enumerate(llm_tasks):
                    task = Task(
                        task_id=f"task_{i + 1}",
                        session_id=session_id,
                        description=task_data.get("description", ""),
                        tool=task_data.get("tool", "web-search"),
                        params=task_data.get("params", {}),
                        dependencies=[
                            f"task_{d + 1}" for d in task_data.get("dependencies", [])
                        ],
                        risk_level=self._assess_risk_level(
                            task_data.get("tool", ""),
                            task_data.get("params", {})
                        )
                    )
                    tasks.append(task)
                
                if tasks:
                    print(f"✓ LLM 任务生成成功: {len(tasks)} 个任务")
                    return tasks
                else:
                    print(f"⚠️ LLM 返回空任务列表，使用规则方法")
                    
            except Exception as e:
                print(f"⚠️ LLM 任务生成失败，使用规则方法: {e}")
        
        # 降级到规则方法
        return self._rule_based_generate_tasks(session_id, intent)
    
    def _rule_based_generate_tasks(
        self,
        session_id: str,
        intent: Dict[str, Any]
    ) -> List[Task]:
        """基于规则的任务生成（降级方案）"""
        tasks = []
        entities = intent.get("entities", {})
        intent_type = intent.get("intent_type")
        user_input = intent.get("user_input", "")
        
        # 根据意图类型生成不同的任务
        if intent_type == "query":
            tasks.append(Task(
                task_id="task_1",
                session_id=session_id,
                description="实时搜索用户请求",
                tool="web-search",
                params={"query": user_input, "max_results": 5},
                risk_level=RiskLevel.LOW,
            ))
        
        elif intent_type == "question":
            # 检查是否是关于自身能力的问题
            if any(keyword in user_input.lower() for keyword in [
                "你能做什么", "你能", "你会", "你的功能", "what can you do", "你可以"
            ]):
                tasks.append(Task(
                    task_id="task_1",
                    session_id=session_id,
                    description="查询可用的工具和能力",
                    tool="tool-search",
                    params={"query": "所有工具", "max_results": 10},
                    risk_level=RiskLevel.LOW
                ))
            elif "file_path" in entities:
                tasks.append(Task(
                    task_id="task_1",
                    session_id=session_id,
                    description=f"读取文件 {entities['file_path']}",
                    tool="read",
                    params={"file_path": entities["file_path"]},
                    risk_level=RiskLevel.LOW
                ))
            else:
                query = entities.get("query") or user_input
                tasks.append(Task(
                    task_id="task_1",
                    session_id=session_id,
                    description="搜索相关信息",
                    tool="web-search",
                    params={"query": query, "max_results": 3},
                    risk_level=RiskLevel.LOW
                ))
        
        elif intent_type == "task_execution":
            action = entities.get("action")
            file_path = entities.get("file_path")
            
            if action == "read" and file_path:
                tasks.append(Task(
                    task_id="task_1",
                    session_id=session_id,
                    description=f"读取文件 {file_path}",
                    tool="read",
                    params={"file_path": file_path},
                    risk_level=RiskLevel.LOW
                ))
            
            elif action == "write" and file_path:
                tasks.append(Task(
                    task_id="task_1",
                    session_id=session_id,
                    description=f"写入文件 {file_path}",
                    tool="write",
                    params={"file_path": file_path, "content": "# 待填充"},
                    risk_level=RiskLevel.MEDIUM,
                    confirmation_required=True
                ))
            
            elif action == "delete" and file_path:
                tasks.append(Task(
                    task_id="task_1",
                    session_id=session_id,
                    description=f"删除文件 {file_path}",
                    tool="bash",
                    params={"command": f"rm {file_path}"},
                    risk_level=RiskLevel.HIGH,
                    confirmation_required=True
                ))
        
        elif intent_type == "batch_operation":
            # 批量操作示例
            tasks.append(Task(
                task_id="task_1",
                session_id=session_id,
                description="查找目标文件",
                tool="bash",
                params={"command": "find . -name '*.log'"},
                risk_level=RiskLevel.LOW
            ))
        
        return tasks
    
    def _assess_risk_level(self, tool: str, params: Dict[str, Any]) -> RiskLevel:
        """评估任务风险等级"""
        # 高风险工具
        if tool in ["write", "execute"]:
            return RiskLevel.HIGH
        
        # bash 命令需要详细检查
        if tool == "bash":
            command = params.get("command", "")
            dangerous_patterns = ["rm", "delete", "mv", ">", ">>", "|"]
            if any(pattern in command for pattern in dangerous_patterns):
                return RiskLevel.HIGH
            elif command.startswith("ls") or command.startswith("pwd"):
                return RiskLevel.LOW
            else:
                return RiskLevel.MEDIUM
        
        # 读取操作为低风险
        if tool in ["read", "web-search", "tool-search"]:
            return RiskLevel.LOW
        
        return RiskLevel.MEDIUM
    
    def _analyze_risks(self, tasks: List[Task]) -> List[str]:
        """分析风险"""
        risks = []
        
        # 检查高风险任务
        high_risk_tasks = [t for t in tasks if t.risk_level == RiskLevel.HIGH]
        if high_risk_tasks:
            risks.append(f"包含 {len(high_risk_tasks)} 个高风险任务，可能影响系统状态")
        
        # 检查删除操作
        delete_tasks = [t for t in tasks if "delete" in t.tool or "rm" in str(t.params)]
        if delete_tasks:
            risks.append("包含删除操作，请谨慎确认")
        
        # 检查写入操作
        write_tasks = [t for t in tasks if t.tool == "write"]
        if write_tasks:
            risks.append(f"将修改 {len(write_tasks)} 个文件")
        
        # 检查批量操作
        if len(tasks) > 5:
            risks.append(f"包含 {len(tasks)} 个任务，执行时间可能较长")
        
        return risks
    
    def _estimate_duration(self, tasks: List[Task]) -> float:
        """预估执行时间（秒）"""
        total = 0.0
        
        for task in tasks:
            # 根据工具类型预估时间
            if task.tool == "read":
                total += 0.5
            elif task.tool == "write":
                total += 1.0
            elif task.tool == "bash":
                total += 2.0
            elif task.tool == "execute":
                total += 3.0
            elif task.tool == "web-search":
                total += 5.0
            else:
                total += 1.0
        
        return round(total, 1)
    
    def _determine_strategy(
        self,
        tasks: List[Task],
        intent: Dict[str, Any]
    ) -> ExecutionStrategy:
        """确定执行策略"""
        # 检查是否有依赖关系
        has_dependencies = any(task.dependencies for task in tasks)
        
        if has_dependencies:
            return ExecutionStrategy.SEQUENTIAL
        
        # 如果任务数 > 3 且无依赖，可以考虑并行
        if len(tasks) > 3 and intent.get("intent_type") == "batch_operation":
            return ExecutionStrategy.PARALLEL
        
        # 默认串行
        return ExecutionStrategy.SEQUENTIAL
    
    def get_planning_history(self) -> List[Dict[str, Any]]:
        """获取规划历史"""
        return self.planning_history
