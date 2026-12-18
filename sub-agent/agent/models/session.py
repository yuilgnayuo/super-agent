from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, ConfigDict, Field


class SessionMode(str, Enum):
    """会话模式"""
    ASK = "ask"      # 问答模式：可调用受限只读工具
    PLAN = "plan"    # 规划模式：复杂/高危任务，先完整输出计划等待用户确认
    CRAFT = "craft"  # Craft模式（原AUTO）：简单短任务，边规划边执行
    AUTO = "craft"   # 向后兼容别名，映射到CRAFT

    @classmethod
    def _missing_(cls, value):
        if value == "auto":
            return cls.CRAFT


class SessionStatus(str, Enum):
    """会话状态"""
    PENDING = "pending"           # 等待处理
    RUNNING = "running"           # 运行中
    WAITING_CLARIFICATION = "waiting_clarification"
    WAITING_APPROVAL = "waiting_approval"  # 等待批准（Plan模式）
    NEEDS_REVIEW = "needs_review"
    PARTIAL = "partial_success"
    COMPLETED = "completed"       # 完成
    FAILED = "failed"            # 失败
    CANCELLED = "cancelled"      # 已取消
    TIMEOUT = "timeout"          # 超时


class Session(BaseModel):
    """会话模型"""
    session_id: str = Field(..., description="会话唯一ID")
    user_id: Optional[str] = Field(None, description="用户ID")
    user_input: str = Field(..., description="用户原始请求")
    mode: Optional[SessionMode] = Field(None, description="工作模式")
    status: SessionStatus = Field(default=SessionStatus.PENDING, description="会话状态")
    
    # 上下文
    context: Dict[str, Any] = Field(default_factory=dict, description="会话上下文")
    workspace: Optional[str] = Field(None, description="工作目录")
    
    # 配置
    config: Dict[str, Any] = Field(default_factory=dict, description="会话配置")
    timeout: int = Field(default=300, description="超时时间（秒）")
    
    # 执行信息
    plan_id: Optional[str] = Field(None, description="关联的计划ID")
    tasks_completed: int = Field(default=0, description="已完成任务数")
    tools_called: List[str] = Field(default_factory=list, description="调用的工具列表")
    
    # 结果
    result: Optional[Dict[str, Any]] = Field(None, description="最终结果")
    final_answer: Optional[str] = Field(None, description="最终答案")
    
    # 时间戳
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")
    started_at: Optional[datetime] = Field(None, description="开始时间")
    completed_at: Optional[datetime] = Field(None, description="完成时间")
    
    # 统计
    total_time: Optional[float] = Field(None, description="总耗时（秒）")
    
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "session_id": "sess_abc123",
                "user_input": "读取 data.json 并统计记录数",
                "mode": "auto",
                "status": "completed",
                "workspace": "/project",
                "tasks_completed": 2,
                "tools_called": ["read", "execute"],
                "final_answer": "文件包含 2 条记录",
                "total_time": 3.2
            }
        }
    )
