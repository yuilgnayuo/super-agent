from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, ConfigDict, Field


class TaskStatus(str, Enum):
    """任务状态"""
    PENDING = "pending"      # 等待执行
    RUNNING = "running"      # 执行中
    COMPLETED = "completed"  # 完成
    FAILED = "failed"        # 失败
    SKIPPED = "skipped"      # 跳过


class RiskLevel(str, Enum):
    """风险等级"""
    LOW = "low"        # 低风险
    MEDIUM = "medium"  # 中风险
    HIGH = "high"      # 高风险


class Task(BaseModel):
    """任务模型"""
    task_id: str = Field(..., description="任务唯一ID")
    session_id: str = Field(..., description="所属会话ID")
    description: str = Field(..., description="任务描述")
    
    # 工具调用
    tool: str = Field(..., description="使用的工具名称")
    params: Dict[str, Any] = Field(default_factory=dict, description="工具参数")
    
    # 依赖关系
    required_result_fields: List[str] = Field(default_factory=list, description="验收要求的非空结果字段")
    dependencies: List[str] = Field(default_factory=list, description="依赖的任务ID列表")
    
    # 风险评估
    risk_level: RiskLevel = Field(default=RiskLevel.LOW, description="风险等级")
    confirmation_required: bool = Field(default=False, description="是否需要用户确认")
    
    # 执行信息
    status: TaskStatus = Field(default=TaskStatus.PENDING, description="任务状态")
    result: Optional[Dict[str, Any]] = Field(None, description="执行结果")
    error: Optional[Dict[str, Any]] = Field(None, description="错误信息")
    
    # 重试配置
    retry_count: int = Field(default=0, description="已重试次数")
    max_retries: int = Field(default=3, description="最大重试次数")
    
    # 时间戳
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")
    started_at: Optional[datetime] = Field(None, description="开始时间")
    completed_at: Optional[datetime] = Field(None, description="完成时间")
    execution_time: Optional[float] = Field(None, description="执行耗时（秒）")
    
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "task_id": "task_1",
                "session_id": "sess_abc123",
                "description": "读取文件 data.json",
                "tool": "read",
                "params": {"file_path": "data.json"},
                "dependencies": [],
                "risk_level": "low",
                "status": "completed",
                "execution_time": 0.4
            }
        }
    )
