# SQLite fixtures

Databases written by **released** versions of Binex, used to test that the
current code upgrades them (`tests/unit/stores/test_sqlite_migrations.py`).
Do not edit them by hand — regenerate with the release itself.

| File | Written by | Contents |
|---|---|---|
| `binex-v0.8.1.db` | `binex==0.8.1` from PyPI | one `binex hello` run (`hello-world`, completed, 2 execution records); `user_version = 0` |
| `binex-v0.9.0.db` | `binex==0.9.0` from PyPI | one `binex hello` run (`hello-world`, completed, 2 execution records); `user_version = 19` |
| `binex-v0.10.0.db` | `binex==0.10.0` from PyPI | one `binex hello` run (`hello-world`, completed, 2 execution records); `user_version = 19` |
| `binex-v0.11.0.db` | `binex==0.11.0` from PyPI | one `binex hello` run (`hello-world`, completed, 2 execution records); `user_version = 21` |
| `binex-v0.11.2.db` | `binex==0.11.2` from PyPI | one `binex hello` run (`hello-world`, completed, 2 execution records); `user_version = 21` |
| `binex-v0.11.3.db` | `binex==0.11.3` from PyPI | one `binex hello` run (`hello-world`, completed, 2 execution records); `user_version = 22` |

Regenerate (then add a row for each new release):

```bash
d=$(mktemp -d)
BINEX_STORE_PATH="$d" uvx --from 'binex==0.8.1' binex hello
sqlite3 "$d/binex.db" 'PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode=DELETE;'
cp "$d/binex.db" tests/fixtures/sqlite/binex-v0.8.1.db
```
