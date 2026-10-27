# GuLuNote 本机启动记录

时间：2026-10-27，20:23 起（北京时间）。运行方式：Docker Compose。运行代码基准：`ff3879d`，本轮只增加启动记录。

**访问地址：http://127.0.0.1:8000**

本次已启动应用、数据库和 Codex 授权服务，保持运行，供实际验收使用。验收时创建的笔记、附件和授权会保留在本次环境中。

## 本次使用的位置

| 内容 | 位置 |
| --- | --- |
| 项目 | `/home/gulu/study/GuLuNote` |
| 启动配置 | 项目根目录 `.env`，权限 `600` |
| 附件、日志、备份等文件 | `/home/gulu/.local/share/gulunote`，权限 `700` |
| 数据库 | Docker 卷 `gulunote_mysql-data` |
| Codex 授权 | Docker 卷 `gulunote_codex-auth` |
| Codex 私有通信 | Docker 卷 `gulunote_codex-ipc` |
| Compose 项目名 | `gulunote`，已写入 `.env`，启动脚本会读取 |

数据库密码已随机生成并保存在 `.env`，没有写进本记录。不要重新生成或替换已有密码，否则会与现有数据库不一致。

## 1. 检查现有环境

在项目目录执行了以下检查：

```bash
cd /home/gulu/study/GuLuNote
git status --short --branch
git log -2 --oneline
docker ps -a --format '{{.Names}}\t{{.Status}}\t{{.Ports}}'
docker images --format '{{.Repository}}:{{.Tag}}'
ss -ltnp | rg ':(8000|8443|3306|18011|18021)\b'
docker context show
id -u
id -g
```

检查结果：8000、8443 端口空闲；原有验收容器已停止；当前用户 UID/GID 为 `1000:1000`，与应用容器一致。项目根目录没有 `.env`，本次数据目录也尚未创建，因此为这次实际使用准备了新环境。

## 2. 创建配置和数据目录

下面保留实际使用的配置生成方式。它只在首次启动时执行一次；现在 `.env` 已存在，日常使用直接跳到后面的启动命令。

```bash
python3 - <<'PY'
from pathlib import Path
import os
import secrets

root = Path('/home/gulu/.local/share/gulunote')
assert not Path('.env').exists(), '已有配置请保留，不要覆盖'
root.mkdir(parents=True, exist_ok=True, mode=0o700)
values = {
    'COMPOSE_PROJECT_NAME': 'gulunote',
    'MYSQL_PASSWORD': secrets.token_hex(24),
    'MYSQL_ROOT_PASSWORD': secrets.token_hex(24),
    'GULUNOTE_DATA_ROOT': str(root),
    'GULUNOTE_HOSTS': '127.0.0.1,localhost',
    'GULUNOTE_ORIGINS': 'http://127.0.0.1:8000,http://localhost:8000',
    'GULUNOTE_TLS_CERT': '',
    'GULUNOTE_TLS_KEY': '',
}
fd = os.open('.env', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as file:
    file.write('\n'.join(key + '=' + value for key, value in values.items()) + '\n')
PY

stat -c '%a %U %G %n' .env /home/gulu/.local/share/gulunote
git check-ignore .env
```

结果：配置权限为 `600`，数据目录权限为 `700`；`.env` 被本地 Git 忽略，不纳入文档提交。

## 3. 核对配置、构建和启动

```bash
docker compose --env-file .env -f deploy/compose.yaml config --quiet

bash scripts/bootstrap.sh --mode compose \
  > docs/run/2026-10-27/01-build.log 2>&1

bash scripts/start.sh --mode compose \
  > docs/run/2026-10-27/02-start.log 2>&1
```

结果：配置检查通过，应用、数据库初始化程序和 Codex 服务镜像构建完成。数据库启动并通过检查后，初始化程序成功退出，应用随后启动。

- [构建日志](01-build.log)
- [启动日志](02-start.log)

## 4. 检查应用是否可用

```bash
bash scripts/doctor.sh --mode compose \
  > docs/run/2026-10-27/03-status.log

curl -fsS http://127.0.0.1:8000/api/v1/health/ready \
  > docs/run/2026-10-27/04-ready.json
```

检查通过：应用和 MySQL 均正常运行，应用返回 `ready: true`。数据库结构版本为 `6f8bae938482`。一次性 `migrate` 容器退出码为 `0`，属于正常情况。

另外执行了进程检查：

```bash
docker compose --env-file .env -f deploy/compose.yaml exec -T app python - <<'PY'
from pathlib import Path
import json

commands = [
    path.read_bytes().replace(b'\0', b' ').decode(errors='replace')
    for path in Path('/proc').glob('[0-9]*/cmdline') if path.exists()
]
result = {
    'supervisor': any('app.supervisor.main' in command for command in commands),
    'api': any('uvicorn app.main:admin' in command for command in commands),
    'worker': any('app.worker.main' in command for command in commands),
}
assert all(result.values()), result
print(json.dumps(result, indent=2))
PY
```

主进程、API 和后台 worker 均在运行，见 [进程检查](07-processes.json)。

- [容器状态](03-status.log)
- [应用就绪结果](04-ready.json)

## 5. 检查 Codex 服务

先查看实际安装的官方程序版本：

```bash
docker compose --env-file .env -f deploy/compose.yaml exec -T codex \
  codex --version > docs/run/2026-10-27/05-codex-version.txt
```

实际版本为 `codex-cli 0.163.0`。版本命令提示只读文件系统中无法建立 PATH 快捷路径，但返回码为 `0`；服务使用官方程序的完整路径运行，后续通信检查通过。

再从应用容器检查与授权服务的通信。这个检查只读取一个独立检查目录的状态，不发起账号授权或模型调用：

```bash
docker compose --env-file .env -f deploy/compose.yaml exec -T app python - <<'PY'
from pathlib import Path
from uuid import uuid4
import httpx
import os

path = Path(os.environ['GULUNOTE_CODEX_SOCKET'])
assert path.is_socket()
with httpx.Client(
    transport=httpx.HTTPTransport(uds=str(path)),
    timeout=45,
    trust_env=False,
) as client:
    result = client.post('http://codex/call', json={
        **{key: str(uuid4()) for key in ('library_id', 'library_epoch', 'provider_id')},
        'action': 'status',
    })
    result.raise_for_status()
    assert result.json()['data']['version'] == '0.163.0'
print('Codex 服务通信正常')
PY
```

检查结果：私有套接字连接正常，文件权限为 `600`，见 [Codex 服务检查](06-codex-service.json)。

## 6. 检查实际页面

在应用容器内用 Chromium 打开了首页和设置页面，完成以下只读检查：

- 首页返回 HTTP 200，GuLuNote 页面正常显示。
- “设置 → AI 服务”可以打开。
- 接入方式中有“Codex 官方账号”。
- 没有捕获到页面脚本错误，检查未创建笔记或服务商配置。

结果见 [浏览器检查](08-browser.json)。最初从独立开发容器检查时，其 `127.0.0.1` 指向开发容器自身，连接失败；改为在应用容器内检查后通过。另一次自动化使用了过于严格的按钮名称匹配，修正检查选择器后通过。这两项没有修改应用代码。

通过检查时使用的命令如下：

```bash
docker compose --env-file .env -f deploy/compose.yaml exec -T app python - <<'PY'
from playwright.sync_api import sync_playwright, expect
import json

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    response = page.goto('http://127.0.0.1:8000', wait_until='domcontentloaded')
    assert response.status == 200
    expect(page.get_by_text('GuLuNote', exact=True).first).to_be_visible()
    page.goto('http://127.0.0.1:8000/settings', wait_until='domcontentloaded')
    page.get_by_role('button', name='AI 服务').click()
    expect(page.get_by_label('接入方式')).to_be_visible()
    assert page.get_by_label('接入方式').locator('option[value="codex"]').count() == 1
    assert not errors, errors
    print(json.dumps({'home': 'passed', 'codex_option': 'passed', 'errors': errors}))
    browser.close()
PY
```

## 现在怎样验收和登录 Codex

1. 在这台电脑的浏览器打开 **http://127.0.0.1:8000**。
2. 可以先新建笔记、保存、搜索，再检查历史和附件。
3. 要登录 Codex，打开 **设置 → AI 服务**，新建配置，接入方式选择 **Codex 官方账号**。模型可以先留空，填好服务名称后保存。
4. 点击 **使用官方账号授权**，按页面指引打开官方页面、输入设备码。若官方页面要求先启用设备授权，按官方提示设置。
5. 授权成功后点击 **查看可用模型**，再点 **编辑** 填写选定模型，执行 **测试连接**。
6. 到 **AI 助手** 中选择该配置和笔记范围，再提问。

账号登录由你在官方页面完成。运行记录不保存密码、设备码或令牌。授权状态与模型是否能调用是两项检查，需要分别确认。

当前局域网 HTTPS 入口尚未启用；先使用上面的本机地址即可。

## 后续常用命令

以下都在 `/home/gulu/study/GuLuNote` 下执行。

```bash
# 查看状态
bash scripts/doctor.sh --mode compose

# 查看最近的运行日志；Ctrl+C 只退出日志查看
docker compose --env-file .env -f deploy/compose.yaml logs --tail=100 -f app codex

# 下次启动
bash scripts/start.sh --mode compose

# 验收结束后需要停止时，再执行这条；正常停止保留数据
bash scripts/stop.sh --mode compose
```

本次完成后保持服务运行。完整备份与恢复按 [项目 README](../../../README.md#完整备份和恢复) 操作，日常停止不要使用 `down -v`。
