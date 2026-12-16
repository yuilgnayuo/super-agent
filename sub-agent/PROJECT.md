# AI Agent 项目

这是一个完整的通用 Agent 基础功能实现。

## 项目已迁移

本项目已从 `ai-workspace` 迁移到 `ai-agent` 目录，所有功能保持完整。

## 快速启动

```bash
# 进入项目目录
cd ai-agent

# 1. 设置虚拟环境（如果还未创建）
python3 -m venv venv
source venv/bin/activate

# 2. 安装依赖
pip install -r requirements.txt

# 3. 运行测试
python test_quick.py

# 4. 启动服务
./start.sh
# 或
python -m uvicorn agent.api.main:app --reload
```

## 访问服务

- API 文档: http://localhost:8000/docs
- 健康检查: http://localhost:8000/
- 工具列表: http://localhost:8000/tools

## 文档

- [需求文档](./通用Agent基础功能需求文档-v1.0.md)
- [实现总结](./实现总结.md)
- [交付清单](./项目交付清单.md)

## 项目结构

```
ai-agent/
├── agent/              # 核心代码
│   ├── core/          # 核心模块
│   ├── tools/         # 工具集
│   ├── models/        # 数据模型
│   └── api/           # API 接口
├── tests/             # 测试
├── venv/              # 虚拟环境
├── requirements.txt   # 依赖
├── test_quick.py      # 快速测试
└── start.sh          # 启动脚本
```

## 特性

- ✅ 三种工作模式（Ask、Plan、Auto）
- ✅ 六个基础工具
- ✅ SSE 流式输出
- ✅ RESTful API
- ✅ 完整测试

更多信息请查看项目文档。
