# 正式站账号和 Paper 2 部署

IGCSE Physics Paper 4 复用同一问答题服务。使用 `python -B data/working/pages_prototype/services/import_physics_paper4.py` 读取已核对的 0625 交接包，在 `data/working/pilots/0625_p4/` 生成 SQLite 和配套原卷页图。部署时把该目录中的 `bank.sqlite`、`bank_captures/` 和 `review_captures/` 一同交给服务器私有发布目录。入口为 `/pages/physics-igcse-paper-4.html`。教师登录后可在「待复核题目」中对照原因、原卷和评分标准。待复核列表、详情及图片均由服务端检查教师角色。正式练习的评分标准若与待复核题共页，向学生显示当前题的官方评分条目。

GitHub Pages 的 Paper 4 入口嵌入正式站提供的练习页面。教师在正式站弹窗登录并授权后，嵌入页可用有效期一小时的临时授权批改 Paper 4。退出正式站账号会撤销授权。教师批改没有网站每日次数上限，学生保留现有额度。

9709 Mathematics 使用 `python -B data/working/pages_prototype/services/import_maths_9709.py` 导入，构建环境需要 Pillow 和 pypdfium2。私有部署包需要包含 `data/working/pilots/9709_p1/`、`data/working/pilots/9709_p3/` 中各自的 `bank.sqlite`、`bank_captures/` 和 `review_captures/`，并先同步带有数学入口的静态发布。Paper 1 和 Paper 3 的加载状态分别为 `mathsPaper1` 和 `mathsPaper3`。Paper 3 中旧卷向量题保留原 Paper 1 出处，Paper 4 Mechanics 已有公开题库，加载状态为 `mathsPaper4`。Paper 5 为筹备入口。

更新 A2 Pure Mathematics 3 时，运行 `python -B data/working/pages_prototype/services/import_maths_9709.py --paper3-update --output <测试输出目录>`。脚本核验 `data/raw/Maths/9709` 下的 Paper 3 交接资料和来源 ZIP，在测试目录中生成合并后的 `9709_p3`。核验题库后使用整套 `9709_p3` 更新私有发布。待复核目录沿用 `/api/account/maths-p3-review/`，仅教师可访问。

腾讯云上的 Caddy 继续读取 `/var/lib/caiwei-site/current`，并将首页、账号接口和 Paper 2 的相关路径转给仅监听回环地址的 `caiwei-account.service`。静态站同步切换发布目录后，账号服务会读取同一版本的界面与选择题答案键。`/api/account/health` 返回已加载的静态提交和 Paper 2、批改服务状态。

部署包根目录包含 `services/` 以及 `data/working/pilots/9702_p2/` 下的 `pilot.sqlite`、`bank.sqlite`、所需试点图片和 `bank_captures/`。上传到服务器私有目录，校验 SHA-256，在服务器把包中的 `services/tencent/install.sh` 提取出来，再以管理员运行。

```bash
sudo bash install.sh <部署包路径> <版本标识>
```

公开问答题统一使用魔搭 `Qwen/Qwen3.5-35B-A3B`。将[魔搭访问令牌](https://modelscope.cn/my/myaccesstoken)以 `MODELSCOPE_API_KEY` 保存在 `/etc/caiwei-account/modelscope.env`，文件设为 root 所有、权限 `0600`。`grading-options` 返回魔搭和凭据配置状态。题库通过 `grading_mode` 区分已核对评分细则、按已匹配的官方评分图计分，以及只识别笔迹并等待复核。已有评分依据的题和 Mechanics 图像评分均可用合成图片验收。

「识别笔迹」使用各题库的 `POST /recognize`，只提交蓝色笔迹图层，逐页返回识别全文。识别全文随浏览器内存中的答题草稿显示。该入口与 AI 批改共用账号权限、学生额度和并发限制，计分与进度同步由原有答题入口处理。

应用由独立的 `caiwei-account` 用户运行。学生账号、作答、日历、学习计划和 Paper 2 批改记录保存在 `/var/lib/caiwei-account/accounts.sqlite`。批改结果保留分数和评语，答题图片用于当次模型识别。测试账号数据库与正式数据库分开。

安装脚本先校验 Caddy 配置和题库，再切换服务，健康检查未通过会恢复上一版服务与配置。上一版 Caddy 配置保存在 `/var/backups/caiwei-app.*`。日常检查可使用 `systemctl status caiwei-account`、`journalctl -u caiwei-account` 及 `curl -fsS https://caiweialevel.cn/api/account/health`。

在线页面的账号入口由 `/account-ui.js` 单独加载。题库脚本或会话请求加载期间，右上角仍可打开登录窗口。教师账号登录后显示「教师后台」。管理员在服务器上以 `caiwei-account` 运行 `account_production.py --set-teacher <用户名>`，同时填写服务单元中的 `--site`、`--workspace`、`--database` 参数。密码从标准输入读取。已有同名教师账号会保留账号 ID 并退出旧会话。公开注册仍创建学生账号。
