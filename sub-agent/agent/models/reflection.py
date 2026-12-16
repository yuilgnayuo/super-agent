"""
反思相关的数据模型
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, ConfigDict, Field


class IssueType(str, Enum):
    """问题类型"""
    PARAMETER_ERROR = "parameter_error"       # 参数错误
    TOOL_UNAVAILABLE = "tool_unavailable"     # 工具不可用
    PERMISSION_DENIED = "permission_denied"   # 权限拒绝
    LOGIC_ERROR = "logic_error"               # 逻辑错误
    TIMEOUT = "timeout"                       # 超时
    DEPENDENCY_FAILED = "dependency_failed"   # 依赖失败
    UNKNOWN = "unknown"                       # 未知错误


class Issue(BaseModel):
    """问题模型"""
    task_id: str = Field(..., description="任务 ID")
    issue_type: IssueType = Field(..., description="问题类型")
    description: str = Field(..., description="问题描述")
    error_message: Optional[str] = Field(None, description="错误信息")
    suggestion: Optional[str] = Field(None, description="改进建议")


class Reflection(BaseModel):
    """反思模型"""
    reflection_id: str = Field(..., description="反思唯一 ID")
    plan_id: str = Field(..., description="关联的计划 ID")
    round_number: int = Field(..., description="反思轮次")
    
    # 目标达成情况
    is_goal_achieved: bool = Field(..., description="是否达成目标")
    confidence: float = Field(..., ge=0.0, le=1.0, description="置信度 (0-1)")
    
    # 问题诊断
    issues: List[Issue] = Field(default_factory=list, description="发现的问题列表")
    
    # 改进建议
    suggestions: List[str] = Field(default_factory=list, description="改进建议列表")
    
    # 决策
    should_replan: bool = Field(default=False, description="是否需要重新规划")
    new_tasks: List[Dict[str, Any]] = Field(default_factory=list, description="新增任务")
    
    # 最终答案
    final_answer: Optional[str] = Field(None, description="最终答案（如果目标达成）")
    
    # 元数据
    execution_summary: Dict[str, Any] = Field(default_factory=dict, description="执行摘要")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="反思时间")
    
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "reflection_id": "refl_abc123",
                "plan_id": "plan_def456",
                "round_number": 1,
                "is_goal_achieved": False,
                "confidence": 0.6,
                "issues": [
                    {
                        "task_id": "task_1",
                        "issue_type": "permission_denied",
                        "description": "文件读取权限不足"
                    }
                ],
                "suggestions": ["调整文件权限", "使用其他工具"],
                "should_replan": True,
                "new_tasks": []
            }
        }
    )


class ReflectionHistory(BaseModel):
    """反思历史"""
    session_id: str = Field(..., description="会话 ID")
    reflections: List[Reflection] = Field(default_factory=list, description="反思列表")
    total_rounds: int = Field(default=0, description="总轮次")
    final_status: str = Field(default="pending", description="最终状态")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="更新时间")
