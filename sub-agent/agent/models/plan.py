from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, ConfigDict, Field
from .task import Task


class PlanStatus(str, Enum):
    """计划状态"""
    PENDING_APPROVAL = "pending_approval"  # 等待批准
    APPROVED = "approved"                  # 已批准
    REJECTED = "rejected"                  # 已拒绝
    EXECUTING = "executing"                # 执行中
    COMPLETED = "completed"                # 已完成
    FAILED = "failed"                      # 失败


class ExecutionStrategy(str, Enum):
    """执行策略"""
    SEQUENTIAL = "sequential"  # 串行执行
    PARALLEL = "parallel"      # 并行执行
    CONDITIONAL = "conditional"  # 条件执行


class Plan(BaseModel):
    """计划模型"""
    plan_id: str = Field(..., description="计划唯一ID")
    session_id: str = Field(..., description="所属会话ID")
    goal: str = Field(..., description="用户原始请求描述")
    
    # 任务列表
    tasks: List[Task] = Field(default_factory=list, description="任务列表")
    
    # 执行策略
    execution_strategy: ExecutionStrategy = Field(
        default=ExecutionStrategy.SEQUENTIAL,
        description="执行策略"
    )
    
    # 风险提示
    risks: List[str] = Field(default_factory=list, description="风险提示列表")
    
    # 预估
    estimated_duration: Optional[float] = Field(None, description="预估执行时间（秒）")
    
    # 状态
    status: PlanStatus = Field(default=PlanStatus.PENDING_APPROVAL, description="计划状态")
    
    # 用户反馈
    user_action: Optional[str] = Field(None, description="用户操作：approve/reject/modify")
    modifications: Optional[Dict[str, Any]] = Field(None, description="用户修改内容")
    rejection_reason: Optional[str] = Field(None, description="拒绝原因")
    
    # 时间戳
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")
    approved_at: Optional[datetime] = Field(None, description="批准时间")
    completed_at: Optional[datetime] = Field(None, description="完成时间")
    
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "plan_id": "plan_def789",
                "session_id": "sess_abc123",
                "goal": "读取 data.json 并统计记录数",
                "tasks": [
                    {
                        "task_id": "task_1",
                        "description": "读取文件",
                        "tool": "read",
                        "params": {"file_path": "data.json"}
                    }
                ],
                "execution_strategy": "sequential",
                "estimated_duration": 3.0,
                "status": "pending_approval"
            }
        }
    )
