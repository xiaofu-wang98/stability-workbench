# 稳研工作台

稳研工作台管理稳定性方案、质量标准、CoA、研究表、历史检测结果和受控交付。默认以 Windows 本机应用运行，浏览器使用唯一入口 `/workbench/`。

## 首次启动

准备 Python 3.12、Windows Python Launcher、Node.js 24 和 npm。安装需要访问配置好的 PyPI 与 npm 源。在项目根目录执行：

```powershell
.\setup.cmd
.\start.cmd --home D:\stability-workbench-data
```

启动后访问 `http://127.0.0.1:8772/`。首次指定一个新的数据目录，工作台将创建当前格式的 SQLite 数据库。进入项目页创建第一个业务项目。平台检项目录供各项目选择和复用。

- 加 `--no-browser` 可只启动服务。加 `--port 0` 可自动分配端口。实际地址打印在启动日志。
- `/health` 检查服务是否可用。登录角色、数据库目录和源码提交可在 `/api/v1/runtime` 核对。接口定义在 `/docs`。
- 扫描 PDF 支持归档、原件核对和手工登记。OCR 按钮在公司识别服务接入后启用。

## IT 交接文档

| 需要了解的内容 | 文档 |
| --- | --- |
| 系统边界、层次、存储以及关键依赖 | [架构](ARCHITECTURE.md) |
| 功能入口、模块职责和维护脚本 | [代码导航](docs/脚本职责.md) |
| 业务操作顺序、数据状态与交付来源 | [业务流程与数据规则](docs/业务流程与数据规则.md) |
| 业务规则明细和 Office 模板填写 | [主要规则](docs/主要规则.md) · [标准模板填表](docs/标准模板最小改动填表说明.md) |
| 启动、备份、身份接入和 OCR 适配 | [部署运维与 OCR 接入](docs/部署运维与OCR接入.md) |
| 删除范围、验证方法与结果 | [清理与验收](docs/清理与验收.md) |
| 历代入口和业务口径差异 | [新旧差异清单](docs/新旧差异清单.md) |
| HTTP 路径、请求模型与示例 | [HTTP 接口](contracts/v1/HTTP.md) · [OpenAPI](contracts/v1/openapi.json) |

## 开发验证

在仓库根目录运行 `.venv\Scripts\python.exe -m pytest`。前端检查命令为 `npm --prefix frontend/workbench run typecheck` 和 `npm --prefix frontend/workbench run build`。涉及接口模型时运行 `.venv\Scripts\python.exe scripts\generate_contracts.py` 更新合同文件。已知基线差异请见 [新旧差异清单](docs/新旧差异清单.md)。
