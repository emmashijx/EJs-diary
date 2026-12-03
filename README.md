# EJ's Diary

一个家庭共用的狗狗照护日记。可以查看和完成日常与周期照护任务、记录饮食和排便，并接收网页提醒。应用使用 Flask 和 SQLite，家庭成员凭邀请注册。

## 本地运行

使用 Python 3.12，在仓库目录执行以下命令。

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/bootstrap.py .env
set -a
. ./.env
set +a
export APP_PREFIX=/ej-diary
export APP_ORIGIN=http://127.0.0.1:8000
(umask 077; python -m flask --app app issue-family-invites emma > .env.invites)
python -m flask --app app run --port 8000
```

打开 `.env.invites` 中的邀请链接，注册管理员账户后进入 [EJ's Diary](http://127.0.0.1:8000/ej-diary/)。之后可以在「我的」页面邀请其他家庭成员。

SQLite 数据存放在 `data/`。请妥善保管 `.env` 和邀请链接。
