"""Five scripted tasks of 20 steps each. They stand in for agent work, and call no model.

Every step is one shell command in ``/work``. ``/net`` stands in for the package registries,
so an install writes what a download would write, without a network.
"""

from __future__ import annotations

from dataclasses import dataclass

WHEELS = "mkdir -p ~/.cache/pip; cp /net/wheels/{0}* ~/.cache/pip/; "
PIP = "pip install -q --no-index --find-links /net/wheels "
PSQL = "psql -h /tmp -U postgres -qAt "
AS_POSTGRES = "su postgres -c "


@dataclass(frozen=True)
class Task:
    name: str
    steps: tuple[str, ...]
    #: The step to branch from on the other node, and what the branch runs.
    branch_from: int
    branch: tuple[str, ...]
    #: Whether nothing writes between two steps. If not, the live tree can differ from the snapshot.
    quiet: bool = True


CODE_EDIT = Task(
    "code-edit",
    (
        "tar xf /net/src/django.tar.gz && mv django-5.2.1 django && cd django && git init -q",
        "cd django && git config user.email a@example.com && git config user.name a && git add -A"
        " && git commit -qm start",
        WHEELS.format("asgiref") + PIP + "--break-system-packages asgiref sqlparse",
        "cd django && grep -rn 'def slugify' django | head; sed -n 1,80p django/utils/text.py",
        "cd django/tests && PYTHONPATH=.. python3 runtests.py utils_tests.test_text --parallel 1",
        "cd django && printf '\\n\\ndef shout(value):\\n    return str(value).upper()\\n'"
        " >> django/utils/text.py",
        "cd django/tests && PYTHONPATH=.. python3 runtests.py utils_tests.test_text --parallel 1",
        "cd django && printf 'from django.test import SimpleTestCase\\nfrom django.utils.text import shout\\n"
        "\\n\\n"
        "class ShoutTests(SimpleTestCase):\\n"
        '    def test_it(self):\\n        self.assertEqual(shout("a"), "A")\\n\''
        " > tests/utils_tests/test_shout.py",
        "cd django/tests && PYTHONPATH=.. python3 runtests.py utils_tests.test_shout --parallel 1",
        "cd django && git add -A && git commit -qm 'add shout' && git show --stat | tail -3",
        "cd django && for f in html http timezone; do sed -i '1i # reviewed' django/utils/$f.py; done;"
        " git diff --stat",
        "cd django/tests && PYTHONPATH=.. python3 runtests.py utils_tests --parallel 1 | tail -3",
        "cd django && git status --short && git log --oneline | head",
        "cd django && grep -rl 'gettext_lazy' django --include=*.py | head -60"
        " | xargs sed -i 's/gettext_lazy as _/gettext_lazy as _  # i18n/'",
        "cd django && python3 -m compileall -q django",
        "cd django && git checkout -q . && git status --short",
        "cd django/tests && PYTHONPATH=.. python3 runtests.py template_tests --parallel 1 | tail -3",
        "cd django && git gc -q",
        "printf 'Added shout() and its test.\\n' > NOTES.md",
        "cd django && find . -name __pycache__ -prune -exec rm -r {} +",
    ),
    branch_from=10,
    branch=(
        "cd django/tests && PYTHONPATH=.. python3 runtests.py utils_tests.test_shout --parallel 1",
        "cd django && printf '# branch\\n' >> django/utils/text.py && git commit -qam branch"
        " && git log --oneline",
    ),
)

GENERATE = """cat > gen.py <<'END'
import numpy as np, pandas as pd
r = np.random.default_rng(1)
n = 900_000
t = pd.DataFrame({"id": range(n), "group": r.integers(0, 500, n), "x": r.normal(size=n), "y": r.random(n)})
t.to_csv("data.csv", index=False)
END"""

PYTHON_DATA = Task(
    "python-data",
    (
        "python3 -m venv venv",
        ". venv/bin/activate; " + WHEELS.format("numpy") + PIP + "numpy",
        ". venv/bin/activate; " + WHEELS.format("pandas") + PIP + "pandas",
        ". venv/bin/activate; " + WHEELS.format("scipy") + PIP + "scipy",
        ". venv/bin/activate; pip list",
        GENERATE,
        ". venv/bin/activate; python3 gen.py; ls -l data.csv",
        ". venv/bin/activate; python3 -c 'import pandas as pd;"
        ' pd.read_csv("data.csv").groupby("group").agg("mean").to_csv("means.csv")\'',
        "sed -i 's/500/600/' gen.py; cat gen.py",
        ". venv/bin/activate; python3 -c 'import numpy as np, pandas as pd;"
        ' np.save("data.npy", pd.read_csv("data.csv").to_numpy())\'',
        "seq 900000 910000 | sed 's/$/,1,0.5,0.5/' >> data.csv",
        ". venv/bin/activate; python3 -c 'import numpy as np;"
        ' a = np.load("data.npy", mmap_mode="r+");'
        " a[np.random.default_rng(2).integers(0, len(a), 2000), 2] = 0;"
        " a.flush()'",
        ". venv/bin/activate; python3 -c 'import numpy as np; from scipy import stats;"
        ' print(stats.describe(np.load("data.npy")[:, 2]))\' > stats.txt',
        "gzip -k data.csv",
        ". venv/bin/activate; " + WHEELS.format("pydantic") + PIP + "requests pydantic",
        "mkdir parts && split -n l/200 data.csv parts/p",
        "rm data.csv",
        ". venv/bin/activate; pip uninstall -q -y scipy",
        "printf '# Report\\n' > report.md; head -20 means.csv >> report.md",
        "tar czf results.tgz report.md stats.txt means.csv parts",
    ),
    branch_from=12,
    branch=(
        ". venv/bin/activate; python3 -c 'import numpy as np; from scipy import stats;"
        ' print(stats.describe(np.load("data.npy")[:, 2]))\' > stats.txt; cat stats.txt',
        "sed -i 's/600/700/' gen.py",
    ),
)

MAKE = "make -j8 MALLOC=libc >/dev/null 2>&1"
SERVER_UP = "src/redis-server --daemonize yes --save '' --dir /work/redis; sleep 0.5; "

C_BUILD = Task(
    "c-build",
    (
        "tar xf /net/src/redis.tar.gz && mv redis-7.2.8 redis",
        "cd redis && ls && head -50 README.md",
        "cd redis && " + MAKE,
        "cd redis && src/redis-server --version",
        "cd redis && sed -i 's/Hello Redis/Hello Again/; 1i /* edited */' src/server.c",
        "cd redis && " + MAKE,
        "cd redis && " + SERVER_UP + "src/redis-cli set a 1; src/redis-cli shutdown nosave",
        "cd redis && printf '\\n#define EDITED 1\\n' >> src/server.h",
        "cd redis && " + MAKE,
        "cd redis && " + SERVER_UP + "src/redis-benchmark -q -n 200000 -r 200000 -d 100 -t set;"
        " src/redis-cli save; src/redis-cli shutdown nosave; ls -l dump.rdb",
        "cd redis && grep -rn 'serverLog' src/*.c | wc -l",
        "cd redis && cp src/t_string.c /tmp/t_string.orig && sed -i 's/getCommand/&/' src/t_string.c",
        "cd redis && sed -i '1i /* note */' src/t_string.c && " + MAKE,
        "cd redis && src/redis-check-rdb dump.rdb | tail -3",
        "cd redis && make distclean >/dev/null 2>&1",
        "cd redis && make -j8 MALLOC=libc OPTIMIZATION=-O0 >/dev/null 2>&1",
        "cd redis && strip src/redis-server && ls -l src/redis-server",
        "cd redis && make PREFIX=/usr/local install MALLOC=libc OPTIMIZATION=-O0 >/dev/null 2>&1",
        "printf 'built\\n' > NOTES.md",
        "cd redis && find . -name '*.o' -delete && rm -f dump.rdb",
    ),
    branch_from=9,
    branch=(
        "cd redis && "
        + SERVER_UP
        + "src/redis-cli set b 2; src/redis-cli get b; src/redis-cli shutdown nosave",
        "cd redis && sed -i '1i /* branch */' src/server.c && " + MAKE,
    ),
)

WEB_APP = Task(
    "web-app",
    (
        "cp -r /net/webapp app",
        "cd app && cat package.json src/app.tsx",
        "mkdir -p ~/.npm && cp -r /net/npm-cache/. ~/.npm/ && cp /net/package-lock.json app/"
        " && cd app && npm ci --offline --silent",
        "cd app && npm run test",
        "cd app && npm run build && ls dist/assets",
        'cd app && sed -i \'s/"b", "a"/"b", "a", "c"/\' src/app.tsx && cat src/app.tsx',
        "cd app && npm run build",
        "cd app && npm run lint",
        "cd app && printf 'export const size = (xs: string[]) => xs.length;\\n' > src/size.ts",
        'cd app && printf \'import { expect, test } from "vitest";\\nimport { size } from "./size";\\n'
        'test("size", () => expect(size(["a"])).toBe(1));\\n\' > src/size.test.ts && npm run test',
        "cd app && git init -q && printf 'node_modules\\ndist\\n' > .gitignore"
        " && git config user.email a@example.com && git config user.name a"
        " && git add -A && git commit -qm start",
        'cd app && for i in $(seq 40); do echo "export const v$i = $i;" > src/v$i.ts; done',
        "cd app && npx tsc --noEmit && git add -A && git commit -qm many",
        "cd app && npm run build",
        "cd app && grep -rn sortBy node_modules/lodash-es/*.js | wc -l",
        "cd app && rm src/v*.ts && git commit -qam 'remove many'",
        "cd app && rm -r node_modules",
        "cd app && npm ci --offline --silent",
        "cd app && npm run test && npm run build",
        "cd app && printf '# App\\n' > README.md && git add -A && git commit -qm docs",
    ),
    branch_from=11,
    branch=("cd app && npm run test", "cd app && rm -r dist && npm run build && ls dist/assets"),
)

START_POSTGRES = (
    AS_POSTGRES + "'pg_ctl -w -s -D /work/pg -l /work/pg.log -o \"-k /tmp -c listen_addresses=\" start'"
)

DATABASE = Task(
    "database",
    (
        "mkdir pg && chown postgres pg . && "
        + AS_POSTGRES
        + "'initdb -k -D /work/pg -A trust' && "
        + START_POSTGRES,
        AS_POSTGRES + "'pgbench -h /tmp -i -s 5 -q postgres'",
        PSQL + "-c 'select count(*) from pgbench_accounts'",
        AS_POSTGRES + "'pgbench -h /tmp -c 4 -T 3 postgres'",
        PSQL + "-c 'create table notes(id serial primary key, body text)'"
        " -c \"insert into notes(body) values('one')\"",
        PSQL + "-c \"insert into notes(body) values('two')\"",
        PSQL + "-c 'update pgbench_accounts set abalance = 1 where aid <= 100'",
        PSQL + "-c 'create index on pgbench_accounts(abalance)'",
        PSQL + "-c 'explain analyze select * from pgbench_accounts where abalance = 1'",
        AS_POSTGRES + "'pgbench -h /tmp -c 4 -T 3 postgres'",
        PSQL + "-c 'delete from pgbench_accounts where aid % 10 = 0'",
        PSQL + "-c 'vacuum analyze pgbench_accounts'",
        "pg_dump -h /tmp -U postgres postgres > dump.sql; ls -l dump.sql",
        "sqlite3 local.db 'create table t(id integer primary key, v text);"
        " with recursive n(i) as (select 1 union all select i + 1 from n where i < 200000)"
        " insert into t(v) select hex(randomblob(20)) from n'",
        "sqlite3 local.db 'update t set v = 0 where id % 5000 = 0'",
        "sqlite3 local.db 'create index tv on t(v)'",
        PSQL + "-c 'vacuum full pgbench_accounts'",
        PSQL + "-c 'checkpoint'",
        AS_POSTGRES + "'psql -h /tmp -qAt -c \"copy pgbench_history to stdout\" postgres' > history.tsv",
        "rm dump.sql; " + PSQL + "-c \"insert into notes(body) values('last')\"",
    ),
    branch_from=10,
    branch=(
        "rm -f pg/postmaster.pid /tmp/.s.PGSQL*; "
        + START_POSTGRES
        + "; "
        + PSQL
        + "-c 'create extension if not exists amcheck'"
        " -c \"select 'notes', count(*) from notes\" -c \"select 'accounts', count(*) from pgbench_accounts\""
        " -c \"select bt_index_check('pgbench_accounts_pkey', true)\"",
        PSQL
        + "-c \"insert into notes(body) values('branch')\" -c 'select count(*) from notes'; "
        + AS_POSTGRES
        + "'pg_ctl -s -D /work/pg -m fast stop'",
    ),
    quiet=False,
)

TASKS = (CODE_EDIT, PYTHON_DATA, C_BUILD, WEB_APP, DATABASE)
#: A command per task that ends what its steps left running.
CLEANUP = {"database": AS_POSTGRES + "'pg_ctl -s -D /work/pg -m fast stop'"}
