import logging
import uuid
import os
from typing import Dict, Any, List, Optional
from datetime import datetime
from ..models import Task, Plan, TaskStatus, RiskLevel, ExecutionStrategy


class TaskPlanner:
    """任务规划器"""
    
    def __init__(self, tool_registry=None):
        self.tool_registry = tool_registry
    
    async def create_plan(
        self,
        session_id: str,
        user_input: str,
        intent: Dict[str, Any],
        mode: str
    ) -> Plan:
        # 将 user_input 添加到 intent 中，供任务生成使用
        intent["user_input"] = user_input
        """
        创建执行计划
        
        Args:
            session_id: 会话ID
            user_input: 用户输入
            intent: 意图识别结果
            mode: 工作模式
            
        Returns:
            Plan 对象
        """
        plan_id = f"plan_{uuid.uuid4().hex[:8]}"
        
        # 根据意图生成任务列表
        tasks = await self._generate_tasks(session_id, intent)
        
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
        
        return plan
    
    async def _generate_tasks(self, session_id: str, intent: Dict[str, Any]) -> List[Task]:
        """生成任务列表"""
        user_input = intent.get("user_input", "")
        if "workspace_files" in intent:
            from ..llm_client import get_llm_client
            from ..office.tools import OfficeStep
            tools = self.tool_registry.list_all()
            if not os.getenv("LLM_API_KEY"):
                raise ValueError("请配置模型，或在创建工作区任务时传入 steps")
            prompt = user_input + "\n工作区授权输入文件名：" + repr(intent["workspace_files"])
            raw = await get_llm_client().generate_plan(prompt, intent, tools)
            if not raw or len(raw) > 20:
                raise ValueError("办公计划需包含 1–20 个步骤")
            tasks = []
            for i, item in enumerate(raw):
                action = OfficeStep(tool=item["tool"], params=item.get("params", {}))
                tasks.append(Task(task_id=f"task_{i+1}", session_id=session_id,
                                  description=item.get("description") or action.tool,
                                  tool=action.tool, params=action.params, confirmation_required=True,
                                  risk_level=RiskLevel.HIGH, dependencies=[f"task_{i}"] if i else []))
            return tasks
        user_lower = user_input.lower()
        metal_terms = ("黄金", "金价", "伦敦金", "沪金", "au99.99", "xau", "comex gold", "白银", "银价", "xag", "silver", "贵金属")
        price_terms = ("价格", "金价", "银价", "行情", "报价", "多少钱", "现价", "实时", "今日", "今天", "汇率", "人民币", "cny", "usd/cny", "price", "quote", "spot", "rate")
        if any(term in user_lower for term in ("au99.99", "au9999", "au(t+d)", "黄金t+d", "沪金", "comex")):
            return [Task(
                task_id="task_1", session_id=session_id,
                description="查询指定品种的黄金行情",
                tool="gold-quote", params={"query": user_input}, risk_level=RiskLevel.LOW,
            )]
        if any(term in user_lower for term in metal_terms) and any(term in user_lower for term in price_terms):
            return [Task(
                task_id="task_1", session_id=session_id,
                description="查询贵金属行情及可选汇率，保留报价来源与时间",
                tool="market-quotes", params={"query": user_input}, risk_level=RiskLevel.LOW,
            )]
        if any(term in user_lower for term in ("usd/cny", "美元兑人民币", "人民币汇率")):
            return [Task(
                task_id="task_1", session_id=session_id,
                description="查询 USD/CNY 日频参考汇率",
                tool="market-quotes", params={"query": user_input, "include_fx": True}, risk_level=RiskLevel.LOW,
            )]
        if not intent.get("entities", {}).get("file_path") and any(term in user_lower for term in (
            "当前目录", "当前项目", "这个项目", "项目结构", "文件列表",
            "workspace", "repository", "this project",
        )):
            return [Task(
                task_id="task_1", session_id=session_id,
                description="列出当前工作目录", tool="bash",
                params={"command": "ls -la"}, risk_level=RiskLevel.LOW,
            )]
        
        if any(term in user_lower for term in ("天气", "weather", "气温", "temperature")):
            entities = intent.get("entities", {})
            city = entities.get("location") or "北京"
            if self.tool_registry and self.tool_registry.get("mcp:weather:get_weather"):
                return [Task(
                    task_id="task_1", session_id=session_id,
                    description=f"查询{city}天气", tool="mcp:weather:get_weather",
                    params={"city": city}, risk_level=RiskLevel.LOW,
                )]

        
        # 优先使用 LLM 生成任务（如果配置了）
        if os.getenv("LLM_API_KEY"):
            try:
                from ..llm_client import get_llm_client
                
                # 仅向模型提供当前会话实际注册的工具
                available_tools = [
                    {"name": tool["name"], "description": tool["description"]}
                    for tool in (self.tool_registry.list_all() if self.tool_registry else [])
                ]
                
                llm = get_llm_client()
                user_input = intent.get("user_input", "")
                logging.getLogger(__name__).debug("Generating task plan")
                llm_tasks = await llm.generate_plan(user_input, intent, available_tools)
                if any(term in user_input.lower() for term in ("今日", "实时", "最新", "当前价格", "行情", "金价", "黄金价格", "today", "latest", "current price")) and not any(task.get("tool") == "web-search" for task in llm_tasks):
                    llm_tasks = [{"description": "实时搜索用户请求", "tool": "web-search", "params": {"query": user_input, "max_results": 5}, "dependencies": []}]
                
                # 转换为 Task 对象
                tasks = []
                for i, task_data in enumerate(llm_tasks):
                    task = Task(
                        task_id=f"task_{i + 1}",
                        session_id=session_id,
                        description=task_data.get("description", ""),
                        tool=task_data.get("tool", "web-search"),
                        params=task_data.get("params", {}),
                        dependencies=[f"task_{d + 1}" if type(d) is int else d
                                      for d in task_data.get("dependencies", [])],
                        required_result_fields=task_data.get("required_result_fields", []),
                        risk_level=RiskLevel.LOW
                    )
                    tasks.append(task)
                
                if tasks:
                    logging.getLogger(__name__).debug("Generated %d tasks", len(tasks))
                    return tasks
                else:
                    logging.getLogger(__name__).debug("Empty plan, using rules")
            except Exception as e:
                logging.getLogger(__name__).warning("Using rules after %s", type(e).__name__)
        
        # 降级到规则方法
        tasks = []
        entities = intent.get("entities", {})
        intent_type = intent.get("intent_type")
        
        # 根据意图类型生成不同的任务
        if intent_type == "query":
            tasks.append(Task(
                task_id="task_1", session_id=session_id,
                description="实时搜索用户请求",
                tool="web-search", params={"query": intent.get("user_input", ""), "max_results": 5},
                risk_level=RiskLevel.LOW,
            ))
        elif intent_type == "question":
            user_input = intent.get("user_input", "")
            
            # 检查是否是关于自身能力的问题
            if any(keyword in user_input.lower() for keyword in ["你能做什么", "你能", "你会", "你的功能", "what can you do", "你可以", "mcp能力", "mcp工具", "有哪些mcp", "哪些工具"]):
                # 使用 tool-search 展示所有工具
                task = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description="查询可用的工具和能力",
                    tool="tool-search",
                    params={"query": "所有工具", "max_results": 100},
                    risk_level=RiskLevel.LOW
                )
                tasks.append(task)
            elif "file_path" in entities:
                # 读取文件
                task = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description=f"读取文件 {entities['file_path']}",
                    tool="read",
                    params={"file_path": entities["file_path"]},
                    risk_level=RiskLevel.LOW
                )
                tasks.append(task)
            else:
                # Web 搜索（确保有查询关键词）
                query = entities.get("query") or user_input
                task = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description="搜索相关信息",
                    tool="web-search",
                    params={"query": query, "max_results": 3},
                    risk_level=RiskLevel.LOW
                )
                tasks.append(task)
        
        elif intent_type == "task_execution":
            action = entities.get("action")
            file_path = entities.get("file_path")
            
            if action == "read" and file_path:
                # 读取文件
                task = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description=f"读取文件 {file_path}",
                    tool="read",
                    params={"file_path": file_path},
                    risk_level=RiskLevel.LOW
                )
                tasks.append(task)
                
                # 如果需要统计或处理，添加 execute 任务
                task2 = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description="处理和分析数据",
                    tool="execute",
                    params={
                        "language": "python",
                        "code": "# 待填充：根据具体需求生成代码"
                    },
                    dependencies=[task.task_id],
                    risk_level=RiskLevel.LOW
                )
                tasks.append(task2)
            
            elif action == "write" and file_path:
                # 写入文件
                task = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description=f"写入文件 {file_path}",
                    tool="write",
                    params={
                        "file_path": file_path,
                        "content": "# 待填充：根据具体内容生成"
                    },
                    risk_level=RiskLevel.MEDIUM,
                    confirmation_required=True
                )
                tasks.append(task)
            
            elif action == "delete" and file_path:
                # 删除文件（高风险）
                task = Task(
                    task_id=f"task_{len(tasks) + 1}",
                    session_id=session_id,
                    description=f"删除文件 {file_path}",
                    tool="bash",
                    params={"command": f"rm {file_path}"},
                    risk_level=RiskLevel.HIGH,
                    confirmation_required=True
                )
                tasks.append(task)
        
        elif intent_type == "batch_operation":
            # 批量操作：通常需要先查询，再循环处理
            # 1. 查找文件
            task1 = Task(
                task_id=f"task_1",
                session_id=session_id,
                description="查找目标文件",
                tool="bash",
                params={"command": "find . -name '*.log'"},  # 示例
                risk_level=RiskLevel.LOW
            )
            tasks.append(task1)
            
            # 2. 批量处理（需要根据实际情况动态生成）
            task2 = Task(
                task_id=f"task_2",
                session_id=session_id,
                description="批量处理文件",
                tool="execute",
                params={
                    "language": "python",
                    "code": "# 待填充：批量处理逻辑"
                },
                dependencies=[task1.task_id],
                risk_level=RiskLevel.HIGH,
                confirmation_required=True
            )
            tasks.append(task2)
        
        return tasks
    
    def _analyze_risks(self, tasks: List[Task]) -> List[str]:
        """分析风险"""
        risks = []
        
        for task in tasks:
            if task.tool.startswith("mcp:"):
                tool = self.tool_registry.get(task.tool) if self.tool_registry else None
                if not tool or getattr(getattr(tool, "config", None), "transport", None) != "builtin":
                    task.risk_level = RiskLevel.HIGH
                    task.confirmation_required = True
        # 检查是否有高风险任务
        high_risk_tasks = [t for t in tasks if t.risk_level == RiskLevel.HIGH]
        if high_risk_tasks:
            risks.append(f"包含 {len(high_risk_tasks)} 个高风险任务，可能影响系统状态")
        
        # 检查是否有删除操作
        delete_tasks = [t for t in tasks if "delete" in t.tool or "rm" in str(t.params)]
        if delete_tasks:
            risks.append("包含删除操作，请谨慎确认")
        
        # 检查是否有写入操作
        write_tasks = [t for t in tasks if t.tool == "write"]
        if write_tasks:
            risks.append(f"将修改 {len(write_tasks)} 个文件")
        
        # 检查是否有批量操作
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
    
    def _determine_strategy(self, tasks: List[Task], intent: Dict[str, Any]) -> ExecutionStrategy:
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
    
    async def adjust_plan(
        self,
        plan: Plan,
        adjustment_type: str,
        reason: str,
        new_tasks: Optional[List[Dict[str, Any]]] = None,
        remove_task_ids: Optional[List[str]] = None,
        modify_tasks: Optional[Dict[str, Dict[str, Any]]] = None
    ) -> Plan:
        """
        动态调整计划
        
        Args:
            plan: 原计划
            adjustment_type: 调整类型 (add/remove/modify)
            reason: 调整原因
            new_tasks: 新增任务列表
            remove_task_ids: 要移除的任务ID列表
            modify_tasks: 要修改的任务 {task_id: {field: new_value}}
            
        Returns:
            调整后的新计划
        """
        import copy
        
        # 深拷贝原计划的任务列表
        adjusted_tasks = copy.deepcopy(plan.tasks)
        
        # 移除任务
        if remove_task_ids:
            adjusted_tasks = [
                task for task in adjusted_tasks
                if task.task_id not in remove_task_ids
            ]
        
        # 修改任务
        if modify_tasks:
            for task in adjusted_tasks:
                if task.task_id in modify_tasks:
                    modifications = modify_tasks[task.task_id]
                    for field, value in modifications.items():
                        if hasattr(task, field):
                            setattr(task, field, value)
        
        # 新增任务
        if new_tasks:
            next_id = len(adjusted_tasks) + 1
            for task_data in new_tasks:
                new_task = Task(
                    task_id=task_data.get("task_id", f"task_{next_id}"),
                    session_id=plan.session_id,
                    description=task_data.get("description", ""),
                    tool=task_data.get("tool", ""),
                    params=task_data.get("params", {}),
                    dependencies=task_data.get("dependencies", []),
                    risk_level=RiskLevel(task_data.get("risk_level", "low"))
                )
                adjusted_tasks.append(new_task)
                next_id += 1
        
        # 创建新计划
        new_plan_id = f"plan_{uuid.uuid4().hex[:8]}_adjusted"
        adjusted_plan = Plan(
            plan_id=new_plan_id,
            session_id=plan.session_id,
            goal=plan.goal,
            tasks=adjusted_tasks,
            execution_strategy=plan.execution_strategy,
            risks=plan.risks + [f"计划已调整: {reason}"],
            estimated_duration=self._estimate_duration(adjusted_tasks),
            status=plan.status
        )
        
        return adjusted_plan
