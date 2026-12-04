# 教师后台本地试用

教师后台可以按题库查看首次作答错误率和学生难度评分。服务在同一个本地站点提供学生注册、登录、作答同步与评分。已有账号可继续使用原账号数据库。

在发布仓库根目录运行以下命令。需要 Python 3.10 或更新版本。

```sh
python -B teacher_backend/account_preview.py --database ../caiwei-accounts.sqlite --new-teacher-account
python -B teacher_backend/account_preview.py --database ../caiwei-accounts.sqlite
```

第一条命令创建教师账号并在本地终端输出随机登录凭据。已有账号可以直接运行第二条。访问 `http://127.0.0.1:8891/`，点「账号试用」登录，再打开「教师后台」。

账号 SQLite 路径须位于站点目录之外。完整工作区可用 `--question-db` 指定正式题库 SQLite，服务以只读方式读取并校验答案。直接从发布仓库启动时，服务从同版本的网页发布数据读取答案。

GitHub Pages 托管静态练习页面。教师后台和账号同步需要运行 Python 服务。本地试用服务只监听回环地址。

## AS Physics Paper 2 本地题库

在已有 Paper 2 试点数据的电脑上，从发布仓库根目录启动服务。把下面的工作区路径换成原有项目根目录。

```powershell
python -B teacher_backend/account_preview.py --database ../caiwei-accounts.sqlite --paper2-workspace 'D:\你的项目目录'
```

工作区的 `data/working/pilots/9702_p2/` 需包含 `pilot.sqlite` 和 `captures/`。已有完整题库的工作区还需包含 `bank.sqlite` 和 `bank_captures/`。打开本地首页，点击「AS Physics Paper 2」。完整题库支持按考点组卷、手写作答和 AI 批改，并保留原单题试点入口。相关资料留在本机。批改密钥从本机 `SILICONFLOW_API_KEY` 环境变量读取。
