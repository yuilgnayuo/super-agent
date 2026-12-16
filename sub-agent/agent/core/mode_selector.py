from typing import Optional, Dict, Any
from ..models import SessionMode


class ModeSelector:
    """模式选择器"""
    
    def __init__(self):
        pass
    
    async def select_mode(
        self,
        intent: Dict[str, Any],
        user_mode: Optional[str] = None
    ) -> tuple[SessionMode, str]:
        """
        选择工作模式
        
        Args:
            intent: 意图识别结果
            user_mode: 用户指定的模式
            
        Returns:
            (模式, 选择原因)
        """
        # 1. 如果用户指定了模式，直接使用（兼容auto→craft映射）
        if user_mode:
            if user_mode == "auto":
                mode = SessionMode.CRAFT
                reason = f"用户指定使用 {user_mode} 模式（已映射为 craft）"
            else:
                mode = SessionMode(user_mode)
                reason = f"用户指定使用 {user_mode} 模式"
            return mode, reason
        
        # 2. 根据意图类型选择
        intent_type = intent.get("intent_type")
        complexity = intent.get("complexity")
        has_high_risk = intent.get("has_risks", False)
        requires_multiple_steps = intent.get("requires_multiple_steps", False)
        
        # 问答类 → Ask 模式（可调用受限只读工具）
        if intent_type == "question":
            return SessionMode.ASK, "问答类请求，使用 ask 模式（允许受限只读工具）"
        
        # 高复杂度或高危操作 → Plan 模式（先完整输出计划等待确认）
        if complexity == "high" or has_high_risk:
            reason_parts = []
            if complexity == "high":
                reason_parts.append(f"任务复杂度为 {complexity}")
            if has_high_risk:
                reason_parts.append("包含高危操作")
            return SessionMode.PLAN, f"{', '.join(reason_parts)}，使用 plan 模式等待用户确认"
        
        # 批量操作 → Plan 模式
        if intent_type == "batch_operation":
            return SessionMode.PLAN, "批量操作，使用 plan 模式等待用户确认"
        
        # 长周期任务 → Plan 模式
        if requires_multiple_steps and complexity != "low":
            return SessionMode.PLAN, "多步骤任务，使用 plan 模式等待用户确认"
        
        # 默认 → Craft 模式（简单短任务，边规划边执行）
        return SessionMode.CRAFT, f"简单任务（复杂度: {complexity}），使用 craft 模式自动执行"
