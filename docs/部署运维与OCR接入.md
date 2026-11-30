# 部署运维与 OCR 接入

## 安装和运行

1. 解压源码包，保留目录结构。确保 Python 3.12、Windows Python Launcher、Node.js 24 和 npm 可用。交付验证使用 Python 3.12.10、Node.js 24.18.0、npm 11.16.0。
2. 在源码根目录运行 `setup.cmd`。它创建 `.venv`，安装 `requirements.lock`，以 editable 方式安装本项目，并用 `package-lock.json` 构建 `frontend/workbench/dist/`。
3. 运行 `start.cmd --home D:\stability-workbench-data --port 8772 --no-browser`。首次部署使用新目录。端口冲突会中止启动。启动日志会打印本次实例的地址和数据目录。
4. 检查 `GET /health`、`GET /api/v1/runtime` 和 `GET /api/v1/projects`。新库的项目列表为 `[]`。解压包记录的代码提交应与交付单一致。浏览器打开该端口的根路径。

`start.cmd` 的默认角色是本地管理员。当前角色来自服务配置，权限由 `permissions.py` 和服务层校验。IT 部署到共享服务时应接入公司身份、用户角色映射和网络控制，接入位置为 `api.py` 的 `get_actor` 依赖以及进程装配。API 专用进程入口 `stability-hub-server` 要求显式提供数据目录、项目配置和本地操作者。其可选令牌通过服务环境的 `STABILITY_HUB_API_TOKEN` 提供。

## 备份与恢复

数据库和原件、扫描件及交付为同一份数据。推荐在服务停止或暂停上传、识别、导出及写入后运行下面的命令。目标应为新目录。

```powershell
.\.venv\Scripts\python.exe .\scripts\backup.py --source D:\stability-workbench-data --target D:\stability-workbench-backup
```

脚本用 SQLite backup API 创建一致副本，复制并核对冻结原件、结果交付及扫描件，重写副本中的绝对文件定位，并核对业务行和 SQLite 完整性。恢复时先在隔离端口用 `start.cmd --home <副本>` 验证启动、项目、抽样原件和交付下载。复制时如需改目标路径，应在最终路径创建备份以保持文件定位。业务版本库恢复使用本交付格式。若收到旧版 `history.sqlite`，启动报错并要求新的数据目录。

## 扫描归档和接口

扫描件工作区读取 `GET /api/v1/pdf-ocr/capabilities`。默认返回 `{"recognition_available": false}`，页面仍提供 PDF 上传归档、原件核对和手工条款登记。

| 路径相对 `/api/v1/pdf-ocr` | 当前行为 |
| --- | --- |
| `GET /`、`POST /`（实际根路径无尾斜杠） | 查看列表、按原件 SHA-256 去重归档。当前文件上限 20 MB |
| `GET /{id}`、`GET /{id}/file` | 查询状态和已有已完成写入的页面、校验并读取 PDF 原件 |
| `POST /{id}/start`、`POST /{id}/cancel` | 无公司适配器时对存在的扫描件返回 HTTP 503，错误码 `ocr_provider_unconfigured` |
| `PUT /{id}/pages/{number}/review` | 按页和 revision 保存人工核对，继续保留识别原文 |
| `POST /{id}/specification` | 从已有识别页面或手工指定原件页码登记标准条款，保留原件来源 |

### 公司 API 适配位置

`scan_archive.OcrProvider` 定义 `start(ArchivedScan)`、`cancel(ArchivedScan)`、`state(id, archived_state)` 和 `close()`。在启动装配处把适配器作为 `create_app(..., ocr_provider=...)` 传入。归档层在启动和取消前校验传给适配器的原件 SHA-256。公司密钥、请求超时及外部任务 ID 由适配器侧管理。当前适配器入口为同步接口，远端网络请求应设置时间上限，识别任务使用公司接口的后台任务能力。

如需现有页面复用识别结果，适配器将结果转换为 UTF-8 `pages.jsonl`，逐行包含 `page`、`lines`（`text`、`score`、`polygon`）和 `tables`（`html`）。文件位于 `<数据目录>/pdf-ocr/<sha256>/`。以 LF 结束的完整行会被读取。可先写临时文件再以原子替换发布。读页和核对结果使用现有格式，识别完成时再返回 `completed`。状态值沿用 `archived`、`running`、`completed`、`failed`、`cancelled` 和 `interrupted`。PDF 原件、`name.json`、人工核对文件和已登记条款由应用管理。

接入后验证上传、启动、停止、进程重启、原件哈希、已核对页面和权限。默认交付包未配置公司端地址或凭据。
