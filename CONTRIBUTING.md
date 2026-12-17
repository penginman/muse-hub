# 开发与验证

版本号由根目录 `VERSION` 唯一维护。修改版本时同步更新 `backend/app/core/config.py` 的 `app_version`、`frontend/package.json` 的 `version` 与 `backend/.env.example` 的 `APP_VERSION`，并在 `CHANGELOG.md` 增加条目；`backend/tests/test_version_consistency.py` 会检查三处一致。

## 本地开发

后端（Python 3.11+）：

```bash
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env             # 修改 JWT_SECRET 与 ADMIN_PASSWORD
uvicorn app.main:app --reload --port 8910
```

前端（Node 20+）：

```bash
cd frontend
npm ci
npm run dev
```

## 提交前必须通过

```bash
cd backend && pytest -q --cov=app --cov-report=term-missing --cov-fail-under=80
cd frontend && npm run build
```

测试使用临时 SQLite，并关闭所有后台 Runner 与外部网络，不需要真实 Meta 账号。

## 代码规范

- Python 单个函数不超过 80 行（含 `async def`），Vue 单个文件不超过 400 行。CI 会用 AST 与行数脚本检查。
- 不要把真实 IP、密码、Cookie、Webhook 地址或个人邮箱写进代码、测试、文档和截图。测试里的邮箱一律使用 `example.com`。
- 新增接口必须带 `response_model` 与鉴权依赖，错误提示使用中文，不回显原始异常、代理地址或堆栈。
- 状态迁移（运行、任务）使用带 `rowcount` 校验的条件更新，不要先查后改。
- 涉及并发、鉴权、路径、凭证的改动必须附回归测试。

## 冒烟测试

```bash
cd backend
python scripts/smoke_full_e2e.py --local --mode sandbox --password "<任意测试密码>"
```

`--mode readonly` 只做只读探测，可对线上实例使用（需 `--base-url`）。外部 Meta 请求在 sandbox 中全部由桩替代。

## 提交 PR

1. 一个 PR 只做一件事，说明动机与影响面。
2. 行为变化补测试，用户可见变化补 `CHANGELOG.md`。
3. 不要提交 `.env`、`data/`、`uploads/`、数据库文件与构建产物。
