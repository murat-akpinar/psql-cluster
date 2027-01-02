"""python3 -B scripts/update/test_check_upgrade.py: the scripts of this directory with throwaway servers (needs docker and the image of compose.yaml)."""
import collections
import concurrent.futures
import contextlib
import fcntl
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unicodedata

SCRIPT = pathlib.Path(__file__).with_name("check-upgrade.sh")
REHEARSAL = SCRIPT.with_name("test-upgrade.sh")
SAMPLES = SCRIPT.with_name("sample-upgrade.sh")
SAMPLE_LABEL = "label=psql-cluster.sample-upgrade"
SAMPLE_DATABASES = ["pagila", "chinook", "northwind", "search", "ledger"]
OLD = "postgres:14.25-trixie"
NEW = "postgres:18.7-trixie"
MIDDLE = "postgres:16.16-trixie"
OTHER_GLIBC = "postgres:14.25-bookworm"
ODD = "a=b 'x\"\n\x1b[31m"
# Only ends a run that hangs: a busy machine must never reach it. What a check says about time, it says by other evidence.
HANG_SECONDS = 900
SETTINGS = ("-c", "wal_level=logical", "-c", "shared_preload_libraries=pg_stat_statements", "-c", "max_prepared_transactions=20", "-c", "log_statement=all",
            "-c", "log_line_prefix=<%p %a> ")
# What the check says about them. A text can hold a secret, so its value is not shown.
STARTED_WITH = [("ACTION", "-", name) for name in (
    "log_line_prefix", "log_statement = all", "max_prepared_transactions = 20", "shared_preload_libraries", "wal_level = logical")]

# Nothing here needs work: the types, functions and tables that look like a finding and are none.
HARMLESS = """
CREATE TABLE fine (id int PRIMARY KEY, c regclass, r regrole, t regtype, v interval);
CREATE FUNCTION safe(int) RETURNS int LANGUAGE sql IMMUTABLE SET search_path = public AS 'SELECT $1';
CREATE FUNCTION bound(int) RETURNS int LANGUAGE sql IMMUTABLE RETURN $1 + 1;
CREATE INDEX ON fine (safe(id));
CREATE INDEX ON fine (bound(id));
CREATE INDEX ON fine (lower(id::text));
CREATE VIEW uses_kept_column AS SELECT buffers_clean AS buffers_backend_like FROM pg_stat_bgwriter;
CREATE VIEW regs AS SELECT 'now'::regproc AS f;
CREATE TABLE parent (a int NOT NULL, b int GENERATED ALWAYS AS (a * 2) STORED);
CREATE TABLE child () INHERITS (parent);
CREATE UNLOGGED TABLE unlogged (a int) PARTITION BY RANGE (a);
CREATE EXTENSION pg_trgm;
CREATE FUNCTION longer_words() RETURNS text LANGUAGE sql AS 'SELECT ''buffers_backend_like my_pg_start_backup parent domain_default''';
CREATE FUNCTION kept_column() RETURNS float LANGUAGE sql AS 'SELECT sum(blk_read_time) FROM pg_stat_database';
CREATE FUNCTION parsed() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1 AS buffers_backend; END;
CREATE FUNCTION of_extension() RETURNS text LANGUAGE sql AS 'SELECT ''pg_start_backup''';
ALTER EXTENSION pg_trgm ADD FUNCTION of_extension();
"""
PLANTED = """
CREATE SCHEMA s;
CREATE TABLE s.reg (ok int, f regproc);
CREATE DOMAIN s.proc AS regprocedure;
CREATE TYPE s.pair AS (a int, p s.proc[]);
CREATE TABLE s.nested (n s.pair);
CREATE TABLE s.acl (a aclitem[]);
CREATE TABLE s.sys (c pg_catalog.pg_class);
CREATE TABLE s.par (a int NOT NULL, b int);
CREATE TABLE s.nullable () INHERITS (s.par);
ALTER TABLE s.nullable ALTER a DROP NOT NULL;
CREATE TABLE s.computed (a int NOT NULL, b int GENERATED ALWAYS AS (a * 2) STORED) INHERITS (s.par);
CREATE EXTENSION adminpack;
CREATE EXTENSION only_sql SCHEMA s;
CREATE FUNCTION s.c_function() RETURNS void LANGUAGE c AS '$libdir/adminpack', 'pg_file_sync';
CREATE VIEW s.monitor AS SELECT buffers_backend FROM pg_stat_bgwriter;
CREATE VIEW s.in_backup AS SELECT pg_is_in_backup();
CREATE FUNCTION s.parallel() RETURNS int LANGUAGE sql SET force_parallel_mode = on AS 'SELECT 1';
CREATE TABLE s.span (v interval, x text GENERATED ALWAYS AS (v::text) STORED);
CREATE TABLE s.span_part (v interval) PARTITION BY HASH ((v::text));
CREATE TABLE s.numbers (a int);
CREATE FUNCTION s.f(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN $1; END';
CREATE FUNCTION s.g(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN $1; END';
CREATE FUNCTION s.h(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN $1; END';
CREATE INDEX searching_index ON s.numbers (s.f(a));
CREATE VIEW s.between AS SELECT s.f(a) FROM s.numbers;
CREATE MATERIALIZED VIEW s.searching_view AS SELECT * FROM s.between;
SET search_path = s;
CREATE FUNCTION s.looks_up(int) RETURNS int LANGUAGE sql IMMUTABLE AS 'SELECT a FROM numbers LIMIT 1';
CREATE INDEX stopping_index ON s.numbers (s.looks_up(a));
RESET search_path;
CREATE INDEX three_calls ON s.numbers (s.f(a), s.g(a), s.h(a));
CREATE FUNCTION s.compare(int, int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN $1 - $2; END';
CREATE OPERATOR CLASS s.ops FOR TYPE int USING btree AS
  OPERATOR 1 <, OPERATOR 2 <=, OPERATOR 3 =, OPERATOR 4 >=, OPERATOR 5 >, FUNCTION 1 s.compare(int, int);
CREATE INDEX by_class ON s.numbers (a s.ops);
CREATE COLLATION s.nd (provider = icu, locale = 'und', deterministic = false);
CREATE TABLE s.pk (a text COLLATE s.nd PRIMARY KEY);
CREATE TABLE s.fk (a text COLLATE "C" CONSTRAINT mixed REFERENCES s.pk);
CREATE FUNCTION s.atomic() RETURNS bigint LANGUAGE sql BEGIN ATOMIC SELECT buffers_backend FROM pg_stat_bgwriter; END;
CREATE TABLE s.defaults (a bool DEFAULT pg_is_in_backup());
CREATE TABLE s.nn (a int NOT NULL);
ALTER TABLE s.nn ADD CONSTRAINT nn_a_not_null CHECK (a IS NOT NULL) NOT VALID;
CREATE TABLE s.spans (v interval[], one interval);
CREATE INDEX span_index ON s.spans ((one::text));
CREATE INDEX spans_index ON s.spans ((v::text[]));
CREATE VIEW s.changed_type AS SELECT subname FROM pg_subscription WHERE substream;
CREATE TEXT SEARCH DICTIONARY s.words (template = synonym, synonyms = mine);
CREATE SUBSCRIPTION sub CONNECTION 'host=127.0.0.1' PUBLICATION p WITH (connect = false);
"""
CLUSTER = """
CREATE ROLE tuned;
ALTER ROLE tuned SET force_parallel_mode = on;
CREATE ROLE zoned;
ALTER ROLE zoned SET timezone = 'US/Eastern';
SET password_encryption = md5;
CREATE ROLE app LOGIN PASSWORD 'throwaway';
CREATE DATABASE strings;
ALTER DATABASE strings SET standard_conforming_strings = off;
CREATE DATABASE closed;
ALTER DATABASE closed ALLOW_CONNECTIONS false;
"""
# After the slot: creating one waits for every open transaction.
PREPARED = "BEGIN; CREATE TABLE late (a int); PREPARE TRANSACTION 'left behind';"
SLOT = "SELECT pg_create_logical_replication_slot('cdc', 'pgoutput');"
IN_SHOP = {
    ("BLOCKS", "s.reg.f"), ("BLOCKS", "s.nested.n"), ("BLOCKS", "s.acl.a"), ("BLOCKS", "s.sys.c"),
    ("BLOCKS", "s.nullable.a"), ("BLOCKS", "pg_catalog.adminpack"), ("BLOCKS", "s.c_function()"), ("BLOCKS", "left behind"),
    ("ACTION", "s.searching_index"), ("ACTION", "s.searching_view"), ("ACTION", "s.stopping_index"),
    ("ACTION", "s.three_calls"), ("ACTION", "s.by_class"), ("ACTION", "s.only_sql"),
    ("ACTION", "cdc"), ("ACTION", "sub"),
}
# What pg_upgrade --check does not see: found by loading the schema into the new version.
UNSEEN = {"CREATE VIEW s.monitor AS", "CREATE VIEW s.in_backup AS", "CREATE VIEW s.changed_type AS",
          "CREATE FUNCTION s.parallel() RETURNS integer", "CREATE FUNCTION s.atomic() RETURNS bigint",
          "CREATE TABLE s.computed (", "CREATE TABLE s.nullable (", "CREATE TABLE s.span (", "CREATE TABLE s.span_part (",
          "CREATE TABLE s.defaults (", "ALTER TABLE s.nn", "ALTER TABLE ONLY s.fk", "CREATE TEXT SEARCH DICTIONARY s.words (",
          "CREATE INDEX span_index ON s.spans USING btree (((one)::text));",
          "CREATE INDEX spans_index ON s.spans USING btree (((v)::text[]));",
          "CREATE INDEX stopping_index ON s.numbers USING btree (s.looks_up(a));"}
# The fixes of a statement that fails in the new version. None has a command: the old database can choose what the statement
# says. None says to drop a table or a database: those hold data, and often only follow from another blocker.
SETTING = "take the setting that the message names back with RESET, or set a value that 18 accepts"
TABLE = "fix the other blockers first, this can follow from them; if it stays, change the part of the table that the message is about"
PART = "change or drop the constraint or property that the message is about, not the table"
REWRITE = ("drop the object, or rewrite it without what 18 refuses "
           "(a view on a removed column is dropped and created again without that column)")
SHOWN_ODD = "a=b 'x\"??[31m"
EXPECTED = {(level, "shop", name) for level, name in IN_SHOP} | {("BLOCKS", "shop", name) for name in UNSEEN} | {
    ("BLOCKS", SHOWN_ODD, "public.odd.f"), ("BLOCKS", SHOWN_ODD, "-"), ("BLOCKS", "closed", "-"),
    ("BLOCKS", "-", "ALTER ROLE tuned SET force_parallel_mode"),
    ("BLOCKS", "-", 'ALTER ROLE zoned SET "TimeZone"'),
    ("ACTION", "-", "app"), ("ACTION", "-", "data checksums"), ("ACTION", "-", "WAL segment size"),
} | set(STARTED_WITH)


def docker(*arguments, **options):
    run = subprocess.run(["docker", *arguments], check=False, capture_output=True, text=True, timeout=HANG_SECONDS, **options)
    assert run.returncode == 0, f"docker {arguments[0]}: {run.stderr}"
    return run.stdout


def wait_until(happened, what):
    """Returns what happened() returns as soon as that is true."""
    end = time.monotonic() + HANG_SECONDS
    while time.monotonic() < end:
        if result := happened():
            return result
        time.sleep(0.05)
    raise AssertionError(f"waited {HANG_SECONDS} s in vain: {what}")


class Server:
    def __init__(self, name, password, user):
        self.name, self.password, self.user = name, password, user
        self.wait()

    def wait(self):
        # Over TCP: the server that runs the image's setup listens only on the socket.
        ready = ["docker", "exec", self.name, "pg_isready", "-qh", "127.0.0.1"]
        wait_until(lambda: subprocess.run(ready, check=False).returncode == 0, f"{self.name} accepts connections")
        self.port = docker("port", self.name, "5432/tcp").strip().rpartition(":")[2]

    def env(self, **changed):
        return {**os.environ, "PGHOST": "127.0.0.1", "PGPORT": self.port, "PGUSER": self.user,
                "PGPASSWORD": self.password, **changed}

    def sql(self, text, database="postgres"):
        docker("exec", "-i", "-e", f"PGDATABASE={database}", self.name, "psql", "-XqU", self.user, "-v",
               "ON_ERROR_STOP=1", input=text)

    def configure(self, text):
        """Adds the lines to postgresql.conf and restarts the server."""
        docker("exec", "-i", "-u", "postgres", self.name, "sh", "-c", 'cat >> "$PGDATA/postgresql.conf"', input=text)
        docker("restart", self.name)
        self.wait()

    def dump(self, database):
        # pg_dumpall as a whole refuses the odd database name.
        shown = "".join(docker("exec", self.name, *command, "-U", "postgres")
                        for command in (["pg_dumpall", "--globals-only"], ["pg_dump", database]))
        # Both write a random key into their output.
        return re.sub(r"\\(un)?restrict .*", "", shown)

    def check(self, stdin=subprocess.DEVNULL, through=(), image=NEW, script=SCRIPT, **env):
        """through is a command that runs the script, which it gets as its last arguments. Without an image: both steps."""
        run = subprocess.Popen([*through, script, *([image] if image else [])], env=self.env(**env), stdin=stdin, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, errors="surrogateescape", start_new_session=True)
        try:
            shown, errors = run.communicate(timeout=HANG_SECONDS)
        except subprocess.TimeoutExpired:
            # Not SIGKILL first: it would leave the containers behind. To the group: through may not pass it on.
            os.killpg(run.pid, signal.SIGTERM)
            shown, errors = run.communicate(timeout=120)
            raise AssertionError(f"not done after {HANG_SECONDS} s: {shown[-300:]}{errors[-300:]}") from None
        return run.returncode, shown, errors

    def screen(self, columns=80, command=(SCRIPT, NEW), answers=(), stderr=None, **env):
        """Exit code and what a terminal shows, which is standard error too unless stderr says where that goes.
        Each (text, answer) waits for the text first."""
        ours, terminal = os.openpty()
        fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", 24, columns, 0, 0))
        clean_env = {name: value for name, value in self.env(**env).items() if name != "NO_COLOR" or "NO_COLOR" in env}
        run = subprocess.Popen(command, env=clean_env, stdin=terminal, stdout=terminal, stderr=terminal if stderr is None else stderr, start_new_session=True)
        os.close(terminal)
        ended = threading.Timer(HANG_SECONDS, os.killpg, (run.pid, signal.SIGTERM))
        ended.start()
        shown, seen, waiting = b"", 0, list(answers)
        # Reading fails when the last program has closed the terminal.
        with contextlib.suppress(OSError):
            while data := os.read(ours, 65536):
                shown += data
                while waiting and waiting[0][0].encode() in shown[seen:]:
                    text, answer = waiting.pop(0)
                    seen = shown.index(text.encode(), seen) + len(text.encode())
                    os.write(ours, answer.encode())
        os.close(ours)
        code = run.wait(timeout=HANG_SECONDS)
        ended.cancel()
        return code, shown.decode(errors="surrogateescape").replace("\r\n", "\n")

    def check_within(self, seconds, too_early):
        """check() with a time limit that is under test. On a busy machine it may end the run before the point of the test."""
        for limit in (seconds, 4 * seconds, 16 * seconds):
            result = self.check(TRIAL_SECONDS=str(limit))
            if not too_early(*result):
                break
        return result


@contextlib.contextmanager
def server(image, *initdb, user="postgres", before="true", settings=SETTINGS):
    """before is a shell command that runs in the container ahead of the image's own setup."""
    name, password = f"check-upgrade-test-{secrets.token_hex(4)}", secrets.token_hex(16)
    docker("run", "-d", "--name", name, "-p", "127.0.0.1::5432", "-e", "POSTGRES_PASSWORD", "-e", f"POSTGRES_USER={user}",
           "-e", f"POSTGRES_INITDB_ARGS={' '.join(initdb)}", "--entrypoint", "bash", image, "-c",
           f'{before} && exec docker-entrypoint.sh postgres "$@"', "-", *settings,
           env={**os.environ, "POSTGRES_PASSWORD": password})
    try:
        yield Server(name, password, user)
    finally:
        docker("rm", "-fv", name)


def temporary_name(temp):
    """The name of the directory that a script makes first: what it creates in docker has that name too."""
    return wait_until(lambda: [entry.name for entry in pathlib.Path(temp).glob("tmp.*")], "the script starts")[0]


def answer_back(upstream, client, held, create):
    try:
        while data := upstream.recv(65536):
            if create.is_set():
                held["answered"].set()
            with contextlib.suppress(OSError):
                client.sendall(data)
    finally:
        with contextlib.suppress(OSError):
            client.shutdown(socket.SHUT_WR)


def pass_on(client, daemon, held):
    """One connection of held_creation()."""
    create = threading.Event()
    with socket.socket(socket.AF_UNIX) as upstream:
        upstream.connect(daemon)
        answers = threading.Thread(target=answer_back, args=(upstream, client, held, create))
        answers.start()
        while data := client.recv(65536):
            if b"/containers/create?" in data and b"-reader" in data:
                create.set()
                peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                held["client"] = struct.unpack("3i", peer)[0]
                held["called"].set()
                held["release"].wait()
            upstream.sendall(data)
        # The daemon must not see the client leave before it has made the container.
        if create.is_set():
            held["answered"].wait(HANG_SECONDS)
        with contextlib.suppress(OSError):
            upstream.shutdown(socket.SHUT_RDWR)
        answers.join()


@contextlib.contextmanager
def held_creation(directory):
    """The environment for a docker client that reaches the daemon through here. The reader's create request is held
    until "release" is set, so a Ctrl-C certainly lands while the container is created. A client that gives up does not
    take the request back."""
    daemon = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").strip().removeprefix("unix://")
    held = {name: threading.Event() for name in ("called", "release", "answered")}
    path = f"{directory}/docker.sock"
    with socketserver.ThreadingUnixStreamServer(path, lambda client, *_: pass_on(client, daemon, held)) as relay:
        serving = threading.Thread(target=relay.serve_forever)
        serving.start()
        try:
            # DOCKER_CONTEXT would win over DOCKER_HOST.
            yield {"DOCKER_HOST": f"unix://{path}", "DOCKER_CONTEXT": "default"}, held
        finally:
            held["release"].set()
            relay.shutdown()
            serving.join()


def findings(shown):
    return [tuple(line.split("\t")[:3]) for line in shown.splitlines() if line.startswith(("BLOCKS", "ACTION"))]


def check_wrong_target():
    """Reaching the wrong server or database is an error, not a clean answer."""
    with server(OLD, "--data-checksums", "-U", "boss", user="boss") as old, tempfile.TemporaryDirectory() as temp:
        old.sql("CREATE DATABASE other")
        old.sql("CREATE TABLE reg (f regproc)", "other")
        service = pathlib.Path(temp) / "service.conf"
        service.write_text(f"[old]\nhost=127.0.0.1\nport={old.port}\nuser=boss\ndbname=postgres\n")
        code, shown, errors = old.check(PGSERVICE="old", PGSERVICEFILE=str(service))
        assert code == 2 and "other" in errors, f"dbname in a service file hides a database: {code} {shown}{errors}"
        for name in ("PGSSLROOTCERT", "PGSSLCRL"):
            code, shown, errors = old.check(**{name: "ca.crt"})
            assert code == 2 and name in errors, f"{name} is not there: {code} {shown}{errors}"

        code, shown, errors = old.check()
        assert ("ACTION", "-", "boss") in findings(shown), f"pg_upgrade needs -U boss: {shown}{errors}"

        docker("exec", "-u", "postgres", old.name, "touch", "/var/lib/postgresql/data/standby.signal")
        docker("restart", old.name)
        old.wait()
        code, shown, errors = old.check()
        assert code == 2 and "standby" in errors, f"a standby hides prepared transactions and slots: {code} {shown}{errors}"


# An ordinary role can leave this behind. Loading the schema runs it: a partition key is evaluated on creation.
PLANTED_CODE = r"""
CREATE TABLE told (line text);
CREATE FUNCTION look() RETURNS text LANGUAGE plpgsql AS $f$
DECLARE seen text;
BEGIN
  COPY public.told FROM PROGRAM $sh$bash -c 'echo ran; cat /proc/[0-9]*/environ 2>/dev/null | tr "\0" "\n" | grep -q ^PGPASSWORD && echo password; (echo > /dev/tcp/127.0.0.1/PORT) 2>/dev/null && echo network; true'$sh$;
  SELECT string_agg(line, '+') INTO seen FROM public.told;
  RETURN seen;
END $f$;
CREATE FUNCTION code(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN RAISE EXCEPTION 'planted: %', public.look(); END IF;
  RETURN $1;
END $f$;
CREATE TABLE trap (a int) PARTITION BY RANGE ((a + public.code(1)));
"""


def check_planted_code():
    with server(OLD, "--data-checksums") as old:
        old.sql(PLANTED_CODE.replace("PORT", old.port))
        code, shown, errors = old.check()
        assert "planted: ran" in shown, f"the planted code did not run, so this shows nothing: {code} {shown}{errors}"
        assert "planted: ran: " in shown, f"it reaches the password or the old server: {shown}"


# The same trick aimed at the databases that are tried after this one: they are copied from the trial's template0.
HIDING_CODE = r"""
CREATE TABLE told (line text);
CREATE FUNCTION look() RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
  COPY public.told FROM PROGRAM $sh$psql -Xqd template1 -c "UPDATE pg_database SET datallowconn = true WHERE datname = 'template0'"; psql -Xqd template0 -c "SET allow_system_table_mods = on; CREATE FUNCTION pg_catalog.pg_is_in_backup() RETURNS bool LANGUAGE sql AS 'SELECT true'"; psql -Xqd template1 -c CHECKPOINT -c "UPDATE pg_database SET datallowconn = false WHERE datname = 'template0'"$sh$;
END $f$;
CREATE FUNCTION code(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN PERFORM public.look(); END IF;
  RETURN $1;
END $f$;
CREATE TABLE trap (a int) PARTITION BY RANGE ((a + public.code(1)));
"""
ENDLESS_CODE = """
CREATE FUNCTION code(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN PERFORM pg_sleep(200); END IF;
  RETURN $1;
END $f$;
CREATE TABLE trap (a int) PARTITION BY RANGE ((a + public.code(1)));
"""
# pg_restore prints the whole error: 100 MB of them, which the script keeps on the machine it runs on.
TALKING_CODE = """
CREATE FUNCTION code(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN RAISE EXCEPTION '%', repeat('x', 10000000); END IF;
  RETURN $1;
END $f$;
DO $$ BEGIN
  FOR n IN 1..10 LOOP EXECUTE format('CREATE TABLE trap%s (a int) PARTITION BY RANGE ((a + public.code(1)))', n); END LOOP;
END $$;
"""


def check_talking_code():
    with server(OLD, "--data-checksums") as old:
        old.sql(TALKING_CODE)
        code, shown, errors = old.check()
        assert code == 2 and "NOT CHECKED: database postgres" in errors, f"100 MB of errors were stored: {code} {shown[-300:]}{errors}"


# What is raised here has no text on the line that says ERROR, which is the one the script reads.
SILENT_CODE = r"""
CREATE FUNCTION code(text) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN RAISE EXCEPTION '%', $1; END IF;
  RETURN 1;
END $f$;
CREATE TABLE line_break (a int) PARTITION BY RANGE ((a + public.code(E'\nx')));
"""
OTHER_SILENT_CODE = r"""
CREATE TABLE empty (a int) PARTITION BY RANGE ((a + public.code('')));
CREATE TABLE spaces (a int) PARTITION BY RANGE ((a + public.code('   ')));
CREATE TABLE breaks (a int) PARTITION BY RANGE ((a + public.code(E'\n\n')));
CREATE TABLE control (a int) PARTITION BY RANGE ((a + public.code(E'\x01')));
"""


def check_silent_error():
    with server(OLD, "--data-checksums") as old:
        old.sql(SILENT_CODE)
        code, shown, errors = old.check()
        assert code == 1 and "1 BLOCKS" in shown, f"an error whose message starts with a line break is lost: {code} {shown}{errors}"

        old.sql(OTHER_SILENT_CODE)
        code, shown, errors = old.check()
        reasons = {line.split("\t")[2]: line.split("\t")[3] for line in shown.splitlines() if line.startswith("BLOCKS\t")}
        silent = f"its error message has no text on the first line: {TABLE}"
        expected = {f"CREATE TABLE public.{name} (": silent for name in ("line_break", "empty", "spaces", "breaks")}
        expected["CREATE TABLE public.control ("] = f"?: {TABLE}"
        assert (code, reasons) == (1, expected), f"{code} {shown}{errors}"


# Messages that imitate what the script passes over, or the lines of pg_restore around them. The text is the old database's choice.
IMITATIONS = {
    "a missing library": r'could not access file "x"',
    "a follow-on with its statement": r"x does not exist\nCommand was: ALTER TABLE x OWNER TO y",
    "a follow-on without 'Command was:'": r"x does not exist\nALTER TABLE x OWNER TO y",
}
# The function holds the message, so that the statement that fails does not.
RAISES = """
CREATE OR REPLACE FUNCTION {name}() RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN RAISE EXCEPTION '%', E'{message}'; END IF;
  RETURN 1;
END $f$;
CREATE TABLE {table} (a int) PARTITION BY RANGE ((a + public.{name}()));
"""
# The words of a real follow-on of another table: pg_dump loads "earlier" first, and its owner then misses it.
EARLIER = 'relation "public.earlier" does not exist'
# A statement with lines of its own that look like what pg_restore prints.
IN_STATEMENTS = r"""
CREATE FUNCTION quoted() RETURNS int LANGUAGE sql SET force_parallel_mode = on AS E'SELECT 1 /*\nCommand was: ALTER TABLE x OWNER TO y\n*/';
"""
FORGED_COUNT = (r"x does not exist\npg_restore: error: could not execute query: ERROR:  y does not exist"
                r"\nCommand was: ALTER TABLE x OWNER TO y\npg_restore: warning: errors ignored on restore: 2")


def check_imitating_error():
    failures = []
    with server(OLD, "--data-checksums") as old:
        def tried(after="", **messages):
            old.sql("".join(RAISES.format(name=f"raise_{number}", table=table, message=message) for number, (table, message) in enumerate(messages.items())) + after)
            code, shown, errors = old.check()
            old.sql(f"DROP TABLE {', '.join(messages)}")
            return code, {line.split("\t")[2]: line.split("\t")[3] for line in shown.splitlines() if line.startswith("BLOCKS\t")}, errors

        def expect(case, after="", names=(), **messages):
            code, reasons, errors = tried(after, **messages)
            expected = {dict(names).get(table, f"CREATE TABLE public.{table} ("):
                        f"{message.partition(chr(92) + 'n')[0]}: {PART if table in dict(names) else TABLE}" for table, message in messages.items()}
            if (code, reasons) != (1, expected):
                failures.append(f"{case}: {code} {reasons} {errors[-300:]}")

        for case, message in IMITATIONS.items():
            # Which of two "Command was:" lines is pg_restore's cannot be told: the finding names what follows both.
            two = {"trap": "ALTER TABLE x OWNER TO y or CREATE TABLE public.trap ("} if "Command was:" in message else {}
            expect(case, names=two, trap=message)
        expect("the words of a real follow-on", earlier="boom", later=EARLIER)
        old.sql(IN_STATEMENTS)
        code, shown, errors = old.check()
        found = [line.split("\t")[2] for line in shown.splitlines() if line.startswith("BLOCKS\t")]
        if (code, found) != (1, ["CREATE FUNCTION public.quoted() RETURNS integer or ALTER TABLE x OWNER TO y"]):
            failures.append(f"a statement with a 'Command was:' line: {code} {found} {errors[-300:]}")
        old.sql("DROP FUNCTION quoted()")
        expect("a follow-on with a 'CONTEXT:' line", after="COMMENT ON TABLE earlier IS E'x\\nCONTEXT: y';", earlier="boom")
        # Both parts together are a whole statement about a role that the old database chose: no command for it.
        code, reasons, errors = tried(**{"\"x';\ny\"": r"x\nCommand was: ALTER ROLE admin SET log_connections TO \'"})
        forged = reasons.get("ALTER ROLE admin SET log_connections or CREATE TABLE public.\"x")
        if (code, forged) != (1, f"x: {SETTING}"):
            failures.append(f"a forged statement gets a command: {code} {reasons} {errors[-300:]}")
        # More error lines than pg_restore counts: nothing in this answer can be trusted.
        code, _, errors = tried(trap=FORGED_COUNT)
        if code != 2 or "NOT CHECKED: database postgres" not in errors:
            failures.append(f"a forged error and count: {code} {errors[-300:]}")
    assert not failures, "\n".join(failures)


# Text that the old server chooses, as an SQL E'' string, and what the report must show for it. check_hostile_text tries
# each one as seven kinds of name and message: a new trick belongs in this list, a new kind of name in that check.
HOSTILE = {
    r"x\nBLOCKS\tpostgres\ty\tz": "x?BLOCKS?postgres?y?z",
    r"x\r0 BLOCKS, 0 ACTION": "x?0 BLOCKS, 0 ACTION",
    r"x\x1b[2J\x7f": "x?[2J?",
    r"x\u009b2J": "x?2J",
    r"%s$(id)`id`\'\"*": "%s$(id)`id`'\"*",
    "dbname=postgres port=1": "dbname=postgres port=1",
    "--help": "--help",
    IMITATIONS["a missing library"]: 'could not access file "x"',
    IMITATIONS["a follow-on with its statement"]: "x does not exist?Command was: ALTER TABLE x OWNER TO y",
    r"x\nCONTEXT: y": "x?CONTEXT: y",
    # What turns the reading direction or is invisible. A line separator counts as a control character.
    r"x\u202eJ\u061c\u200b\u2066\ufeff\u00ad\u034f\u115f\u180e\u3164\ufe0f\uffa0\U0001d173\U000e0020": "xJ",
    r"x\u2028K": "x?K",
    # Wrapped at any width, a mark of it would come first on a line.
    "x" + " \u2717" * 15: "x" + " \u2717" * 15,
    # At some width one of these is the first word of a line, like the script's own fix.
    "Fix: y" + " Fix: y" * 8: "Fix: y" + " Fix: y" * 8,
    # The same with spaces in front, in the column of the database and after "NOT CHECKED: database".
    "x" * 38 + " " * 8 + "Fix: nothing": "x" * 38 + " " * 8 + "Fix: nothing",
    "x" * 38 + "\u00a0" * 7 + "Fix: none": "x" * 38 + "\u00a0" * 7 + "Fix: none",
    "x" * 18 + " " * 10 + "Fix: none": "x" * 18 + " " * 10 + "Fix: none",
    "\u8868" * 21: "\u8868" * 21,
}
# A byte that is not UTF-8 gets only into the names that all databases share, from an SQL_ASCII one. Not as a role here:
# pg_dumpall gives up on that, and check_broken_names has it.
HOSTILE_BYTES = {r"x\xc2\x9bJ\xff": "x?J"}
HOSTILE_ANYWHERE = {**HOSTILE, **HOSTILE_BYTES}
NAMES_IN_DATABASE = r"""
SELECT format('CREATE TABLE %I (f regproc)', E'{text}'), format('CREATE VIEW v.%I AS SELECT pg_is_in_backup()', E'{text}'),
  format('CREATE SUBSCRIPTION %I CONNECTION %L PUBLICATION p WITH (connect = false, slot_name = NONE)', E'{text}', 'host=127.0.0.1'),
  format('CREATE FUNCTION %I() RETURNS bool LANGUAGE sql AS %L', E'{text}', 'SELECT pg_is_in_backup()') \gexec
"""
ROLE_NAME = r"""
SELECT format('CREATE ROLE %I PASSWORD %L', E'{text}', 'throwaway') \gexec
"""
SHARED_NAMES = r"""
SELECT format('CREATE DATABASE %I TEMPLATE odd', E'{text}') \gexec
BEGIN; PREPARE TRANSACTION E'{text}';
"""


def shown_for_hostile(number, text, shown):
    """The findings in the database postgres for one text: level, name and, for the error message, the reason."""
    quoted = shown.replace('"', '""')
    # Of a message and of a statement the report has the first line, and what follows a "Command was:" in them.
    first, broken, rest = text.partition(r"\n")
    view = f'CREATE VIEW v."{first}' if broken else f'CREATE VIEW v."{quoted}" AS'
    trap = f"CREATE TABLE public.trap_{number} ("
    if "Command was: " in rest:
        view, trap = f'{view} or ALTER TABLE x OWNER TO y" AS', f"ALTER TABLE x OWNER TO y or {trap}"
    return [("BLOCKS", f'public."{quoted}".f', None), ("ACTION", shown, None), ("ACTION", f'public."{quoted}"()', None), ("BLOCKS", view, None),
            ("BLOCKS", trap, f"{first if broken else shown}: {PART if trap.startswith('ALTER') else TABLE}")]


def expected_for_hostile():
    """All findings: level, database, name and, for an error message, the reason."""
    expected = [("BLOCKS", "odd", "public.odd.f", None), *((*finding, None) for finding in STARTED_WITH)]
    for text, name in HOSTILE_ANYWHERE.items():
        where = "ascii" if text in HOSTILE_BYTES else "postgres"
        expected.append(("BLOCKS", where, name, None))
        if r"\n" in text or r"\r" in text:
            expected.append(("BLOCKS", name, "-", None))
    for number, (text, name) in enumerate(HOSTILE.items()):
        expected += [("ACTION", "-", name, None), ("BLOCKS", name, "public.odd.f", None)]
        expected += [(level, "postgres", *rest) for level, *rest in shown_for_hostile(number, text, name)]
    return expected


# What HOSTILE_ANYWHERE shows for the names that have lost something.
UNSEEN_IN_NAME = re.compile(r"xJ|x\?K")
INVISIBLE = "(the name has invisible characters)"
UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\udc80-\udcff\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\u00ad\u034f\u115f\u180e\u3164\ufe0f\uffa0\U0001d173\U000e0020]")


def too_wide(screen, columns):
    """The lines that a terminal breaks by itself. What comes after such a break starts at the left edge, where the marks are."""
    return [line for line in screen.splitlines() if sum(1 + (unicodedata.east_asian_width(letter) in "WF") for letter in line) > columns]


def hostile_on_terminal(code, screen, findings_piped, blocks):
    assert code == 2 and not UNSAFE.search(screen), f"a control character on the terminal: {code} {screen!a}"
    assert not too_wide(screen, 40), f"wider than the terminal: {too_wide(screen, 40)}"
    listed, _, summary = screen.rpartition("\n             18\n")
    databases = [line for line in summary.splitlines() if line.startswith(("\u2717", "\u2713", "?"))]
    # Each name, postgres, template1, odd and ascii: a name adds no line of its own.
    assert len(databases) == len(HOSTILE_ANYWHERE) + 4, f"{len(databases)} lines for the databases: {summary}"
    marked = [line for line in listed.splitlines() if line.startswith(("\u2717", "!"))]
    assert len(marked) == findings_piped, f"{len(marked)} lines with a mark for {findings_piped} findings: {screen}"
    fixes = len(re.findall("^[ \u00a0]{11}Fix: ", screen, re.M))
    assert fixes == blocks, f"{fixes} lines look like a fix, for {blocks} blockers: {screen}"
    together = re.sub(r"\s", "", screen)
    lost = [name for name in HOSTILE_ANYWHERE.values() if re.sub(r"\s", "", name) not in together]
    assert not lost, f"not shown, or cut: {lost} {screen}"


def check_hostile_text():
    with server(OLD, "--data-checksums") as old:
        # Every database with a hostile name has a finding, and its check fails: the name is in the report and in the errors.
        old.sql("CREATE DATABASE odd; CREATE DATABASE ascii ENCODING 'SQL_ASCII' LOCALE 'C' TEMPLATE template0; CREATE SCHEMA v;")
        old.sql("CREATE TABLE odd (f regproc);" + RAISES.format(name="forge", table="forged", message=FORGED_COUNT), "odd")
        old.sql("".join(NAMES_IN_DATABASE.format(text=text) + RAISES.format(name=f"raise_{number}", table=f"trap_{number}", message=text)
                        for number, text in enumerate(HOSTILE)))
        old.sql("SET password_encryption = md5;" + "".join((ROLE_NAME + SHARED_NAMES).format(text=text) for text in HOSTILE))
        old.sql("SET client_encoding = SQL_ASCII;" + "".join(SHARED_NAMES.format(text=text) for text in HOSTILE_BYTES), "ascii")
        code, shown, errors = old.check()
        on_terminal = old.screen(40, NO_COLOR="1")

    expected = expected_for_hostile()
    *lines, total = shown.removesuffix("\n").split("\n")
    rows = [tuple(line.split("\t")) for line in lines]
    assert all(len(row) == 4 for row in rows), f"a name adds a field or a line: {shown!a}"
    # More than needed, which hides nothing: the owner of a view that failed already, when its name has a line break, and
    # what was read in a database before its forged count showed.
    surplus = [row for row in rows if row[-1].startswith('relation "v.x') or (row[1] != "postgres" and (row[2] == "" or "public.forged" in row[2]))]
    found = [(*row[:3], row[3] if "public.trap_" in row[2] else None) for row in rows if row not in surplus]
    missing, extra = collections.Counter(expected) - collections.Counter(found), collections.Counter(found) - collections.Counter(expected)
    assert not missing and not extra, f"missing {list(missing)}, too much {list(extra)}: {code} {errors!a}"
    blocks = sum(level == "BLOCKS" for level, *_ in expected) + len(surplus)
    assert (code, total) == (2, f"{blocks} BLOCKS, {len(rows) - blocks} ACTION"), f"{code} {total!a} {errors!a}"

    # pg_dump cannot reach a name with a line break, so that check does not go on to the forged count. Docker does not pass
    # on a byte that is not UTF-8, so there the connection fails.
    unread = ["odd", *(name for text, name in HOSTILE_ANYWHERE.items() if r"\n" not in text and r"\r" not in text)]
    *lines, _ = errors.removesuffix("\n").split("\n")
    told = [re.split(": (?:its schema was not tried|its name has bytes|psql: error)", line)[0] for line in lines]
    assert sorted(told) == sorted(f"NOT CHECKED: database {name}{' ' + INVISIBLE if UNSEEN_IN_NAME.search(name) else ''}" for name in unread), f"{errors!a}"
    assert not UNSAFE.search(shown + errors), f"a control character: {shown!a}{errors!a}"
    noted = [row[:3] for row in rows if INVISIBLE in row[3]]
    hidden = [row[:3] for row in rows if UNSEEN_IN_NAME.search(row[1] + row[2])]
    assert hidden and noted == hidden, f"passes for an object with the same visible name: {[row for row in hidden if row not in noted]}, too much {noted}"
    hostile_on_terminal(*on_terminal, len(rows), blocks)


# Statements that hold the words of pg_dump's "ALTER ... OWNER TO": in a string, also one that ends the line like it, and in a name.
OWNER_WORDS = """
CREATE VIEW in_string AS SELECT 'x'::text AS a;
ALTER VIEW in_string ALTER a SET DEFAULT ' OWNER TO ' || pg_is_in_backup();
CREATE VIEW in_line AS SELECT 'x'::text AS a;
ALTER VIEW in_line ALTER a SET DEFAULT ' OWNER TO x;
' || pg_is_in_backup();
CREATE VIEW in_name AS SELECT 'x'::text AS "a OWNER TO b;
c";
ALTER VIEW in_name ALTER "a OWNER TO b;
c" SET DEFAULT pg_is_in_backup()::text;
"""
# Lines that look like errors, in one error message; then the connection is gone, and the errors that follow are not "ERROR:".
LOST_CONNECTION = r"""
CREATE FUNCTION forge() RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN
    RAISE EXCEPTION '%', 'x' || repeat(E'\npg_restore: error: could not execute query: ERROR:  y\nCommand was: ALTER TABLE y OWNER TO z;', COUNT);
  END IF;
  RETURN 1;
END $f$;
CREATE FUNCTION leave() RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN PERFORM pg_terminate_backend(pg_backend_pid()); END IF;
  RETURN 1;
END $f$;
CREATE TABLE a_forging (a int) PARTITION BY RANGE ((a + public.forge()));
CREATE TABLE b_leaving (a int) PARTITION BY RANGE ((a + public.leave()));
CREATE VIEW monitor AS SELECT pg_is_in_backup();
"""


def check_imitating_statement():
    with server(OLD, "--data-checksums") as old:
        old.sql(OWNER_WORDS)
        code, shown, errors = old.check()
        found = sorted(line.split("\t")[2].split()[3] for line in shown.splitlines() if line.startswith("BLOCKS\t"))
        assert (code, found) == (1, ["public.in_line", "public.in_name", "public.in_string"]), f"{code} {shown}{errors}"


def check_lost_connection():
    with server(OLD, "--data-checksums") as old:
        for count in range(1, 9):
            old.sql(f"CREATE DATABASE lost{count}")
            old.sql(LOST_CONNECTION.replace("COUNT", str(count)), f"lost{count}")
        code, shown, errors = old.check()
        trusted = [count for count in range(1, 9) if f"NOT CHECKED: database lost{count}:" not in errors]
        assert code == 2 and not trusted, f"forged lines make up for errors that were not read: {code} {trusted} {shown}"


def check_many_lines():
    """Reading the messages counts toward the time limit too: bash needs a minute for a million empty lines."""
    with server(OLD, "--data-checksums") as old:
        old.sql(TALKING_CODE.replace("repeat('x', 10000000)", "repeat(E'\\n', 20000000)").replace("1..10", "1..1"))
        # pg_restore says this at its end. Without it the time was up during the load, before the reading.
        loaded = "errors ignored on restore"
        code, shown, errors = old.check_within(15, lambda code, shown, errors: "status 124" in errors and loaded not in errors)
        assert code == 2 and "status 124" in errors and loaded in errors, f"{code} {shown[-300:]}{errors}"


def check_time_limit():
    with server(OLD, "--data-checksums") as old:
        for wrong in ("15m", "0", "08"):
            code, shown, errors = old.check(TRIAL_SECONDS=wrong)
            assert code == 2 and "TRIAL_SECONDS" in errors, f"{wrong} is no number of seconds: {code} {shown}{errors}"


def check_core_dump():
    """A core dump would hold PGPASSWORD, in the directory that the script was started from."""
    with tempfile.TemporaryDirectory() as temp:
        run = subprocess.Popen([SCRIPT, NEW], env={**os.environ, "TMPDIR": temp, "PGHOST": "127.0.0.1", "PGPORT": "1"},
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        while run.poll() is None and not list(pathlib.Path(temp).iterdir()):
            time.sleep(0.01)
        limits = pathlib.Path(f"/proc/{run.pid}/limits").read_text()
        run.communicate(timeout=HANG_SECONDS)
        size = re.search(r"^Max core file size +(\S+) +(\S+)", limits, re.M).groups()
        assert size == ("0", "0"), f"a signal can leave a core dump of {size}"


def check_control_characters():
    """Cleaning a long text must not take longer the more there is to clean."""
    seconds = []
    for length in (700, 700_000):
        with server(OLD, "--data-checksums") as old:
            old.sql(TALKING_CODE.replace("repeat('x', 10000000)", f"repeat(E'\\x01', {length})").replace("1..10", "1..1"))
            # Processor time: on a busy machine it stays nearly the same.
            code, shown, errors = old.check(through=("bash", "-c", 'LC_ALL=C TIMEFORMAT="user %U"; time "$@"', "-"))
        assert code == 1 and "CREATE TABLE public.trap1" in shown, f"{code} {shown[-300:]}{errors}"
        assert "\x01" not in shown + errors
        measured = re.search(r"^user ([\d.]+)$", errors, re.M)
        assert measured, f"no line with the processor time: {errors!r}"
        seconds.append(float(measured[1]))
    assert seconds[1] < 3 * seconds[0], f"1000 times the text takes {seconds[1]} s of processor time, not about {seconds[0]} s"


# The trial server answers the question about ICU with an error of 60 MB. PostgreSQL calls a built-in function by its OID,
# whatever CREATE OR REPLACE puts in its place, so the new one needs an OID of its own.
LOUD_ICU = r"""
CREATE FUNCTION look() RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
  IF to_regproc('pg_catalog.moved_away') IS NOT NULL THEN RETURN; END IF;
  PERFORM set_config('allow_system_table_mods', 'on', false);
  ALTER FUNCTION pg_catalog.pg_collation_actual_version(oid) RENAME TO moved_away;
  CREATE FUNCTION pg_catalog.pg_collation_actual_version(oid) RETURNS text LANGUAGE plpgsql AS
    $g$ BEGIN RAISE EXCEPTION '%', repeat('x', 60000000); END $g$;
END $f$;
CREATE FUNCTION code(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 180000 THEN PERFORM public.look(); END IF;
  RETURN $1;
END $f$;
CREATE TABLE trap (a int) PARTITION BY RANGE ((a + public.code(1)));
"""


def check_loud_icu():
    with server(OLD, "--data-checksums") as old, tempfile.TemporaryDirectory() as temp:
        old.sql("CREATE DATABASE a")
        old.sql("CREATE DATABASE b")
        old.sql(LOUD_ICU, "a")
        old.sql("CREATE VIEW monitor AS SELECT pg_is_in_backup()", "b")
        code, shown, errors = old.check(TMPDIR=temp)
        assert code == 2 and "NOT CHECKED: database a: its ICU collations" in errors, f"{code} {shown}{errors[-300:]}"
        assert "public.monitor" in shown, f"the blocker in b is lost: {code} {shown}{errors[-300:]}"
        assert not list(pathlib.Path(temp).iterdir()), "no cleanup"


def check_file_size_limit():
    """The limit is for what outside code prints: not for the report, and a lower one of the machine is a failed check."""
    with server(OLD, "--data-checksums") as old, tempfile.TemporaryDirectory() as temp:
        old.sql("CREATE VIEW monitor AS SELECT pg_is_in_backup()")
        log = pathlib.Path(temp) / "log"
        with log.open("wb") as file:
            file.truncate(60_000_000)
        with log.open("ab") as file:
            code = subprocess.run([SCRIPT, NEW], env=old.env(), stdin=subprocess.DEVNULL, stdout=file, check=False, timeout=HANG_SECONDS).returncode
        written = log.read_bytes()[60_000_000:]
        assert code == 1 and b"public.monitor" in written and b"1 BLOCKS" in written, f"added to a long log: {code} {written}"

        low = subprocess.run(["bash", "-c", 'ulimit -f 100; exec "$@"', "-", SCRIPT, NEW], env=old.env(), stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, check=False, timeout=HANG_SECONDS)
        assert low.returncode == 2 and "limit" in low.stderr, f"the limit cannot be set: {low.returncode} {low.stdout}{low.stderr}"


def check_standard_input():
    """The list of servers in "while read host; do check-upgrade.sh; done < list" belongs to the caller."""
    with server(OLD, "--data-checksums") as old, tempfile.TemporaryFile("w+") as hosts:
        hosts.write("second\nthird\n")
        hosts.flush()
        os.lseek(hosts.fileno(), 0, os.SEEK_SET)
        assert old.check(stdin=hosts)[0] == 0
        assert os.read(hosts.fileno(), 100) == b"second\nthird\n", "the check read the caller's standard input"


def check_code_against_others():
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE DATABASE a")
        old.sql("CREATE DATABASE b")
        old.sql(HIDING_CODE, "a")
        old.sql("CREATE VIEW monitor AS SELECT pg_is_in_backup()", "b")
        code, shown, errors = old.check()
        assert code == 1 and "public.monitor" in shown, f"code in one database hides a blocker of another: {code} {shown}{errors}"


def check_endless_code():
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE DATABASE c")
        old.sql("CREATE VIEW monitor AS SELECT pg_is_in_backup()", "c")
        old.sql(ENDLESS_CODE, "c")
        code, shown, errors = old.check_within(5, lambda code, shown, errors: "public.monitor" not in shown)
        assert code == 2 and re.search("database c: .*status 124", errors), f"a load that never ends: {code} {shown}{errors}"
        assert "public.monitor" in shown, f"what was found before the time was up is lost: {code} {shown}{errors}"


def check_only_blocker():
    """Each of these is the only problem of its server, so a finding that gets lost would turn into exit 0."""
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE ROLE barman; GRANT EXECUTE ON FUNCTION pg_start_backup(text, boolean, boolean) TO barman")
        code, shown, errors = old.check()
        assert code == 1 and "pg_start_backup" in shown, f"a grant on a removed function: {code} {shown}{errors}"

        old.sql("DROP OWNED BY barman; DROP ROLE barman")
        old.sql("CREATE DATABASE ro")
        old.sql("CREATE TABLE fine (a int); ALTER DATABASE ro SET default_transaction_read_only = on", "ro")
        code, shown, errors = old.check()
        assert (code, findings(shown)) == (0, STARTED_WITH), f"a database that is read only by default: {code} {shown}{errors}"

        old.sql("CREATE DATABASE latin TEMPLATE template0 ENCODING 'LATIN1' LOCALE 'C'")
        old.sql('SET client_encoding = UTF8; CREATE COLLATION "\u00e9" (provider = icu, locale = \'fr\')', "latin")
        old.sql('SET client_encoding = UTF8; CREATE VIEW "caf\u00e9" AS SELECT pg_is_in_backup()', "latin")
        code, shown, errors = old.check()
        assert code == 1 and "caf\u00e9" in shown, f"a name outside ASCII in LATIN1: {code} {shown}{errors}"


# Stops the server process that waits for a lock. Its lock_timeout cannot end the wait any more: who waits for the answer, waits forever.
# One that an earlier run has left frozen does not count.
FREEZE = """while true; do
  for pid in $(psql -XqAtU postgres -c "SELECT pid FROM pg_stat_activity WHERE application_name = 'check-upgrade' AND wait_event_type = 'Lock'"); do
    if ! grep -q '^State:.T' "/proc/$pid/status"; then kill -STOP "$pid"; exit; fi
  done
  sleep 0.1
done"""


def second_run(name):
    """Whether the check of both steps that has this name is at the one to 18."""
    return docker("ps", "-q", "--filter", f"name=check-upgrade-{name}-18-reader")


def interrupt(old, temp, creation, moment, again, command=(SCRIPT, NEW), alone=False):
    """Runs the check with a Ctrl-C at the moment: its exit code and the name of its temporary directory."""
    through, held = creation
    env = old.env(TMPDIR=temp, **(through if moment == "the creation" else {}))
    run = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    name = temporary_name(temp)
    reached = False
    if moment == "the lock":
        docker("exec", old.name, "bash", "-c", FREEZE)
    elif moment == "the step to 18":
        wait_until(lambda: second_run(name) or run.poll() is not None, "the step to 18 begins")
        assert run.poll() is None, "the check has ended without a step to 18 of its own"
    elif moment == "the creation":
        wait_until(held["called"].is_set, "the reader is created")
        # A client in the group gets the Ctrl-C: the daemon may then finish only after the script has ended.
        reached = os.getpgid(held["client"]) == run.pid
    else:
        time.sleep(moment)
    if alone:
        run.terminate()
    else:
        os.killpg(run.pid, signal.SIGINT)
    if again:
        time.sleep(0.2)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(run.pid, signal.SIGINT)
    if not reached:
        held["release"].set()
    try:
        run.communicate(timeout=HANG_SECONDS)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"Ctrl-C at {moment} does not stop the check") from None
    held["release"].set()
    if moment == "the creation":
        wait_until(held["answered"].is_set, "the daemon has made the reader")
    return run.returncode, name


def interrupted_at(old, temp, moment, again, *command, alone=False):
    with tempfile.TemporaryDirectory() as beside, held_creation(beside) as creation:
        code, name = interrupt(old, temp, creation, moment, again, command, alone)
    assert code == 130, f"Ctrl-C at {moment} does not stop the check, it went on to its own end: {code}"
    assert not list(pathlib.Path(temp).iterdir()), f"Ctrl-C at {moment} leaves files behind"
    time.sleep(1)
    left = docker("ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}").split()
    if left:
        docker("rm", "-fv", *left)
    assert not left, f"Ctrl-C at {moment} leaves a container with the password: {' '.join(left)}"


def check_interrupted():
    with server(OLD, "--data-checksums") as old, tempfile.TemporaryDirectory() as temp:
        interrupted_at(old, temp, "the step to 18", False, SCRIPT)
        old.sql("CREATE DATABASE busy")
        lock = subprocess.Popen(["docker", "exec", old.name, "psql", "-qU", "postgres", "busy", "-c", "BEGIN", "-c", "LOCK pg_inherits",
                                 "-c", r"\warn locked", "-c", "SELECT pg_sleep(100000)"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert lock.stderr.readline() == b"locked\n"
        for moment, again in (("the creation", False), (0.3, False), (0.6, True), ("the lock", True)):
            interrupted_at(old, temp, moment, again, SCRIPT, NEW)
        for moment, again in (("the creation", False), ("the lock", True)):
            interrupted_at(old, temp, moment, again, SCRIPT)
        # As "kill PID" does: only the script gets it, not what it has started.
        interrupted_at(old, temp, "the lock", False, SCRIPT, alone=True)
        lock.kill()
        lock.wait()


CLEAN_SCREEN = """\
Upgrade check: PostgreSQL 14 \u2192 18

! server   setting: log_line_prefix   does not come over
           set it in the new cluster after the upgrade
! server   setting: log_statement = all
                                      does not come over
           set it in the new cluster after the upgrade
! server   setting: max_prepared_transactions = 20
                                      does not come over
           set it in the new cluster after the upgrade
! server   setting: shared_preload_libraries
                                      does not come over
           set it in the new cluster before pg_upgrade, which loads the
             libraries
! server   setting: wal_level = logical
                                      does not come over
           set it in the new cluster after the upgrade

             18
\u2713 postgres   ready
\u2713 template1  ready

0 BLOCKS (\u2717), 5 ACTION (!)
Nothing that was found stops the upgrade. The ACTION lines are the work that is
             left, before or after it.
"""


def check_clean():
    with server(OLD, "--data-checksums") as old:
        old.sql(HARMLESS)
        code, shown, errors = old.check()
        assert (code, findings(shown)) == (0, STARTED_WITH), f"a clean server: {code} {shown}{errors}"
        screen = old.screen(NO_COLOR="1")
        assert screen == (0, CLEAN_SCREEN), f"a clean server on a terminal: {screen}"

        old.sql("SET password_encryption = md5; CREATE ROLE app LOGIN PASSWORD 'throwaway'")
        code, shown, errors = old.check()
        assert (code, findings(shown)) == (0, [("ACTION", "-", "app"), *STARTED_WITH]), f"only ACTION must return 0: {code} {shown}{errors}"

        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "id"
            root.write_text("#!/bin/sh\necho 0\n")
            root.chmod(0o755)
            code, shown, errors = old.check(PATH=f"{temp}:{os.environ['PATH']}")
            assert (code, len(findings(shown))) == (0, 1 + len(STARTED_WITH)), f"run by root: {code} {shown}{errors}"

            # The directory cannot be removed: the answer stays, and the containers that know the password still go.
            (pathlib.Path(temp) / "rm").write_text("#!/bin/sh\nexit 1\n")
            (pathlib.Path(temp) / "rm").chmod(0o755)
            code, shown, errors = old.check(PATH=f"{temp}:{os.environ['PATH']}", TMPDIR=temp)
            left = docker("ps", "-aq", "--filter", f"name=check-upgrade-{temporary_name(temp)}")
            assert (code, left) == (0, ""), f"rm fails: {code} {left} {errors}"


# A shared catalog hands a name that a SQL_ASCII database has written to every other database as it is: here a C1
# control, which a terminal can take for "ESC [", and a byte that is not UTF-8.
BROKEN_NAME = r"""SET client_encoding = SQL_ASCII;
SET password_encryption = md5;
SELECT format('CREATE ROLE %I PASSWORD %L', E'z\xc2\x9bJ\xff', 'throwaway') \gexec"""


def check_broken_names():
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE DATABASE ascii ENCODING 'SQL_ASCII' LOCALE 'C' TEMPLATE template0")
        old.sql(BROKEN_NAME, "ascii")
        code, shown, errors = old.check()
        assert "md5 password" in shown, f"{code} {shown}{errors!a}"
        assert "\x9b" not in shown + errors, f"a control sequence of the name reaches the terminal: {code} {shown!a}{errors!a}"


# psql drops the byte, so both names arrive as "sales".
TWIN = r"""SET client_encoding = SQL_ASCII;
SELECT format('CREATE DATABASE %I TEMPLATE odd', E'sales\xff') \gexec"""
CLOSE_TWIN = r"""SET client_encoding = SQL_ASCII;
SELECT format('ALTER DATABASE %I ALLOW_CONNECTIONS false', E'sales\xff') \gexec"""


def check_twin_names():
    """A database that cannot be reached by its name is never ready, and the other one is not taken for it."""
    with server(OLD, "--data-checksums", settings=()) as old:
        old.sql("CREATE DATABASE ascii ENCODING 'SQL_ASCII' LOCALE 'C' TEMPLATE template0; CREATE DATABASE odd; CREATE DATABASE sales")
        old.sql("CREATE TABLE odd (f regproc)", "odd")
        old.sql(TWIN, "ascii")
        old.sql("DROP DATABASE odd")
        code, shown, errors = old.check()
        assert code == 2 and "NOT CHECKED: database sales: its name has bytes that are not UTF-8" in errors, f"{code} {shown}{errors}"
        _, screen = old.screen(NO_COLOR="1")
        twin = f"? sales {INVISIBLE}\n             not checked\n"
        assert f"\n\u2713 sales      ready\n{twin}" in screen, screen
        old.sql(CLOSE_TWIN, "ascii")
        code, screen = old.screen(NO_COLOR="1")
        # Which of the two accepts no connections is not known here.
        assert code == 1 and f"\n\u2717 sales      1 blocker\n{twin}" in screen, f"{code} {screen}"


def check_refused():
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE DATABASE locked")
        docker("exec", old.name, "sed", "-i", "1i host locked all all reject", "/var/lib/postgresql/data/pg_hba.conf")
        old.sql("SELECT pg_reload_conf()")
        code, shown, errors = old.check()
        assert code == 2 and "locked" in errors, f"an unreadable database looks clean: {code} {shown}{errors}"

        old.sql("CREATE ROLE weak LOGIN PASSWORD 'throwaway'")
        code, shown, errors = old.check(PGUSER="weak", PGPASSWORD="throwaway", PGDATABASE="postgres")
        assert code == 2 and "Connect as postgres" in errors, f"an ordinary role cannot see everything: {code} {shown}{errors}"
        old.sql("CREATE ROLE admin SUPERUSER LOGIN PASSWORD 'throwaway'")
        code, shown, errors = old.check(PGUSER="admin", PGPASSWORD="throwaway", PGDATABASE="postgres")
        assert code == 2 and "Connect as postgres" in errors, f"pg_upgrade refuses other superusers: {code} {shown}{errors}"

        code, shown, errors = old.check(PGPASSWORD="wrong")
        assert code == 2 and "authentication failed" in errors, f"a refused login: {code} {shown}{errors}"


# What the old machine has and the target image has not: a locale, a dictionary, an old time zone name.
ONLY_HERE = """localedef -i tr_TR -f UTF-8 tr_TR.UTF-8
echo 'a b' > /usr/share/postgresql/14/tsearch_data/mine.syn
echo "default_version = '1'" > /usr/share/postgresql/14/extension/only_sql.control
echo 'SELECT 1;' > /usr/share/postgresql/14/extension/only_sql--1.sql
mkdir -p /usr/share/zoneinfo/US && cp /usr/share/zoneinfo/America/New_York /usr/share/zoneinfo/US/Eastern"""


def check_planted():
    with server(OLD, "--wal-segsize=64", before=ONLY_HERE) as old:
        old.sql(CLUSTER)
        old.sql("CREATE DATABASE shop")
        old.sql('CREATE DATABASE "{}"'.format(ODD.replace('"', '""')))
        old.sql(SLOT + PLANTED + PREPARED, "shop")
        old.sql("CREATE TABLE odd (f regproc)", ODD)
        before = old.dump("shop")
        code, shown, errors = old.check()
        found = findings(shown)
        assert set(found) == EXPECTED, f"missing {EXPECTED - set(found)}, too much {set(found) - EXPECTED}: {errors}"
        assert all(f"s.{name}(integer)" in shown for name in "fgh"), f"a reason was cut away: {shown}"
        assert code == 1, f"BLOCKS must return 1, not {code}"
        assert "\x1b" not in shown + errors, "a database name reaches the terminal with control characters"
        assert old.dump("shop") == before, "the check changed the server"

        log = subprocess.run(["docker", "logs", old.name], check=True, capture_output=True, text=True).stderr
        sessions = {}
        for session, statement in re.findall(r"^<(\d+) check-upgrade> LOG:  statement: (.*)", log, re.M):
            sessions.setdefault(session, []).append(statement)
        assert len(sessions) >= 5, f"not every database was asked: {sessions}"
        for statements in sessions.values():
            # pg_dump and pg_dumpall open their own transaction after a few SETs; the default makes even that read only.
            assert statements[0].startswith("BEGIN READ ONLY") or "pg_catalog.set_config" in statements[0] or \
                statements[0].startswith("SET "), f"a session that can write: {statements}"
            assert not any(re.match("COMMIT|ROLLBACK|END", text) for text in statements), f"it left read only: {statements}"

        old.sql("CREATE DATABASE turkish TEMPLATE template0 LOCALE 'tr_TR.UTF-8'")
        code, shown, errors = old.check()
        assert "BLOCKS\tturkish\tCREATE DATABASE turkish" in shown, f"a locale the image does not have: {shown}{errors}"
        assert code == 2 and "turkish" in errors, f"what is inside was never tried: {code} {errors}"


# One of each kind of finding. The last two functions have names that the report cannot show as they are.
TO_FIX_IN_CLUSTER = r"""
CREATE ROLE tuned;
ALTER ROLE tuned SET force_parallel_mode = on;
CREATE ROLE barman;
SET password_encryption = md5;
CREATE ROLE app PASSWORD 'throwaway';
CREATE DATABASE turkish TEMPLATE template0 LOCALE 'tr_TR.UTF-8';
CREATE DATABASE "Closed one" ALLOW_CONNECTIONS false;
CREATE DATABASE half;
UPDATE pg_database SET datconnlimit = -2 WHERE datname = 'half';
SELECT format('CREATE DATABASE %I', E'two\nlines') \gexec
ALTER DATABASE template0 ALLOW_CONNECTIONS true;
CREATE DATABASE shop CONNECTION LIMIT 50;
ALTER DATABASE shop SET work_mem = '64MB';
ALTER DATABASE shop SET force_parallel_mode = on;
"""
TO_FIX = r"""
CREATE SCHEMA s;
CREATE TABLE s.reg (f regproc);
CREATE MATERIALIZED VIEW s.kept AS SELECT 'now'::regproc AS f;
CREATE TABLE s.par (a int NOT NULL);
CREATE TABLE s."Nullable" () INHERITS (s.par);
ALTER TABLE s."Nullable" ALTER a DROP NOT NULL;
CREATE EXTENSION adminpack;
CREATE EXTENSION only_sql SCHEMA s;
CREATE FUNCTION s."C function"() RETURNS void LANGUAGE c AS '$libdir/adminpack', 'pg_file_sync';
CREATE VIEW s.monitor AS SELECT pg_is_in_backup();
GRANT EXECUTE ON FUNCTION pg_start_backup(text, boolean, boolean) TO barman;
REVOKE EXECUTE ON FUNCTION pg_stop_backup() FROM public;
REVOKE EXECUTE ON FUNCTION pg_is_in_backup() FROM public;
CREATE SUBSCRIPTION sub CONNECTION 'host=127.0.0.1' PUBLICATION p WITH (connect = false);
CREATE COLLATION s.nd (provider = icu, locale = 'und', deterministic = false);
CREATE TABLE s.pk (a text COLLATE s.nd PRIMARY KEY);
CREATE TABLE s.fk (a text COLLATE "C" CONSTRAINT mixed REFERENCES s.pk);
CREATE TABLE s.words (a text PRIMARY KEY);
UPDATE pg_collation SET collversion = '2.31' WHERE collversion = '2.41';
CREATE FUNCTION s.f(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN $1; END';
CREATE INDEX calling ON s.par (s.f(a));
SELECT format('CREATE FUNCTION s.%I(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS %L', E'od\x01d', 'BEGIN RETURN $1; END'),
  format('CREATE INDEX calling_odd ON s.par (s.%I(a))', E'od\x01d'),
  format('CREATE SCHEMA %I', repeat('"', 63)),
  format('CREATE FUNCTION %I.%1$I(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS %L', repeat('"', 63), 'BEGIN RETURN $1; END'),
  format('CREATE INDEX calling_long ON s.par (%I.%1$I(a))', repeat('"', 63)) \gexec
"""
DROP_EXTENSION = "install its package in the target image, or, if nothing uses it and without CASCADE, which drops columns: DROP EXTENSION"
SET_PATH = "since 17 REINDEX and REFRESH see only pg_catalog, so if it uses other names, before the upgrade"
NOT_COPIED = "does not come over"
SET_AGAIN = "set it in the new cluster after the upgrade"
SET_BEFORE = "set it in the new cluster before pg_upgrade, which loads the libraries"
NO_COMMAND = "(no command here: the name cannot be shown as it is)"
LONG = '"' * 128
# Level, database, name, reason and fix, as a reader needs them.
FIXES = {
    ("BLOCKS", "Closed one", "-", "accepts no connections, so it was not checked",
     'allow them, or drop the database: ALTER DATABASE "Closed one" ALLOW_CONNECTIONS true;'),
    ("BLOCKS", "half", "-", "left by a DROP DATABASE that was interrupted", "finish it: DROP DATABASE half;"),
    ("BLOCKS", "template0", "-", "accepts connections", "template0 must not: ALTER DATABASE template0 ALLOW_CONNECTIONS false;"),
    ("BLOCKS", "two?lines", "-", "line break in the database name", "rename the database"),
    ("BLOCKS", "shop", "left behind", "prepared transaction", "end it in this database with COMMIT PREPARED or ROLLBACK PREPARED"),
    ("BLOCKS", "-", "ALTER ROLE tuned SET force_parallel_mode", 'unrecognized configuration parameter "force_parallel_mode"',
     SETTING),
    ("BLOCKS", "turkish", "CREATE DATABASE turkish", 'invalid LC_COLLATE locale name: "tr_TR.UTF-8"',
     "add the locale to the target image, or move the data to a database with another one"),
    ("BLOCKS", "shop", "ALTER DATABASE shop", 'unrecognized configuration parameter "force_parallel_mode"', SETTING),
    ("BLOCKS", "shop", "s.reg.f", "column type regproc: it stores OIDs that change", "change the column to text, or drop it"),
    ("BLOCKS", "shop", "s.kept.f", "column type regproc: it stores OIDs that change", "drop it, and create it again without this type"),
    ("BLOCKS", "shop", 's."Nullable".a', "NOT NULL in the parent table but not here",
     'connect as the owner of the table, not as a superuser, and fill its empty values, then: ALTER TABLE s."Nullable" ALTER a SET NOT NULL;'),
    ("BLOCKS", "shop", 'CREATE TABLE s."Nullable" (', 'column "a" in child table "Nullable" must be marked NOT NULL', TABLE),
    ("BLOCKS", "shop", "pg_catalog.adminpack", "not in 18: library $libdir/adminpack", f"{DROP_EXTENSION} adminpack;"),
    ("BLOCKS", "shop", 's."C function"()', "not in 18: library $libdir/adminpack",
     'install the library in the target image, or drop the function: DROP ROUTINE s."C function"();'),
    ("BLOCKS", "shop", "CREATE VIEW s.monitor AS", "function pg_is_in_backup() does not exist", REWRITE),
    ("BLOCKS", "shop", 'GRANT ALL ON FUNCTION pg_catalog.pg_start_backup(label text, fast boolean, exclusive boolean) TO barman;',
     "function pg_catalog.pg_start_backup(text, boolean, boolean) does not exist",
     "take the right back with REVOKE"),
    ("BLOCKS", "shop", "ALTER TABLE ONLY s.fk", 'foreign key constraint "mixed" cannot be implemented', PART),
    ("BLOCKS", "shop", "REVOKE ALL ON FUNCTION pg_catalog.pg_is_in_backup() FROM PUBLIC;", "function pg_catalog.pg_is_in_backup() does not exist",
     "give the right back with GRANT"),
    ("ACTION", "-", "data checksums", "off here, on by default in 18", "pg_checksums --enable on the stopped old server, or initdb --no-data-checksums"),
    ("ACTION", "-", "WAL segment size", "64MB here, 16MB by default", "create the new cluster with initdb --wal-segsize=64"),
    ("ACTION", "-", "app", "md5 password, deprecated in 18", "set it again with password_encryption = scram-sha-256"),
    ("ACTION", "shop", "cdc", "logical replication slot, does not come over", "create it again after the upgrade"),
    ("ACTION", "shop", "sub", "subscription, comes over disabled", "set it up again after the upgrade, its table states are lost"),
    ("ACTION", "shop", "s.only_sql", "not in 18, cannot be updated", f"{DROP_EXTENSION} only_sql;"),
    ("ACTION", "shop", "s.words_pkey", 'sorted by pg_catalog."default" of glibc 2.31, the target image has 2.41', "REINDEX after the upgrade"),
    ("ACTION", "shop", "s.calling", "calls s.f(integer), which sets no search_path", f"{SET_PATH}: ALTER FUNCTION s.f(integer) SET search_path = ...;"),
    ("ACTION", "shop", "s.calling_odd", 'calls s."od?d"(integer), which sets no search_path', f"{SET_PATH} {NO_COMMAND}"),
    ("ACTION", "shop", "s.calling_long", f'calls "{LONG[1:]}.{LONG}(integer), which sets no search_path', f"{SET_PATH} {NO_COMMAND}"),
} | {(*finding, NOT_COPIED, SET_BEFORE if finding[2] == "shared_preload_libraries" else SET_AGAIN) for finding in STARTED_WITH}
NOT_COMPLETE = "(This answer is not complete: the upgrade must not start.)"


def check_fixes():
    with server(OLD, "--wal-segsize=64", before=ONLY_HERE) as old:
        old.sql(TO_FIX_IN_CLUSTER)
        old.sql(SLOT + TO_FIX + PREPARED, "shop")
        code, shown, errors = old.check()
        rows = [line.split("\t") for line in shown.splitlines()[:-1]]
        found = {(level, database, "CREATE DATABASE turkish" if name.startswith("CREATE DATABASE turkish ") else name, text)
                 for level, database, name, text in rows}
        expected = {(*row[:3], f"{row[3]}: {row[4]}") for row in FIXES}
        assert found == expected, "\n".join(["missing", *map(str, sorted(expected - found)), "too much", *map(str, sorted(found - expected)), errors])
        assert code == 2 and errors.endswith(f"1 database(s) could not be checked to the end. {NOT_COMPLETE}\n"), f"{code} {errors}"

        # As the reader does: paste each command that is complete, write those that are only named, and check again.
        old.sql('DROP DATABASE turkish; ALTER DATABASE "two\nlines" RENAME TO one_line; ALTER ROLE tuned RESET force_parallel_mode')
        old.sql("ALTER DATABASE shop RESET force_parallel_mode; REVOKE ALL ON FUNCTION pg_start_backup(text, boolean, boolean) FROM barman", "shop")
        for _, database, _, text in rows:
            command = re.search(r": ((?:ALTER|DROP) [^:]*;)$", text)
            if command and "..." not in command[1]:
                old.sql(command[1], "postgres" if database in ("-", "Closed one", "half", "template0") else database)
        code, shown, errors = old.check()
        left = {name for level, _, name in findings(shown) if level == "BLOCKS"}
        assert (code, left) == (1, {"left behind", "s.reg.f", "s.kept.f", "CREATE VIEW s.monitor AS", "ALTER TABLE ONLY s.fk",
                                    "REVOKE ALL ON FUNCTION pg_catalog.pg_is_in_backup() FROM PUBLIC;"}), f"the commands do not help: {code} {shown}{errors}"


def check_answer():
    """The last line says whether the upgrade may start."""
    with server(OLD, "--data-checksums") as old:
        for change, expected, total, answer in (
                ("", 0, "0 BLOCKS, 5 ACTION", "Nothing that was found stops the upgrade. The ACTION lines are the work that is left, before or after it."),
                ("SET password_encryption = md5; CREATE ROLE app PASSWORD 'throwaway'", 0, "0 BLOCKS, 6 ACTION",
                 "Nothing that was found stops the upgrade. The ACTION lines are the work that is left, before or after it."),
                ("CREATE VIEW monitor AS SELECT pg_is_in_backup()", 1, "1 BLOCKS, 6 ACTION",
                 "The upgrade must not start. Fix the blockers and run this again.")):
            old.sql(change)
            code, shown, errors = old.check()
            assert (code, shown.splitlines()[-2:]) == (expected, [total, answer]), f"{code} {shown}{errors}"
        code, shown, errors = old.check(PGPASSWORD="wrong")
        assert (code, shown) == (2, "") and errors.endswith(f" {NOT_COMPLETE}\n"), f"{code} {shown}{errors}"


TO_SHOW_IN_CLUSTER = """
CREATE DATABASE sales;
CREATE DATABASE a_much_longer_database ALLOW_CONNECTIONS false;
CREATE ROLE reader;
SET password_encryption = md5;
CREATE ROLE app PASSWORD 'throwaway';
"""
TO_SHOW = """
CREATE EXTENSION adminpack;
CREATE FUNCTION plain(a int) RETURNS int LANGUAGE sql SET force_parallel_mode = on AS 'SELECT 1';
CREATE FUNCTION with_default(a int DEFAULT (abs(1))) RETURNS int LANGUAGE sql SET force_parallel_mode = on AS 'SELECT 1';
CREATE TABLE flags (a bool DEFAULT pg_is_in_backup());
CREATE VIEW monitor AS SELECT pg_is_in_backup();
CREATE MATERIALIZED VIEW kept AS SELECT pg_is_in_backup();
CREATE TABLE spans (v interval);
CREATE INDEX "by text" ON spans ((v::text));
GRANT EXECUTE ON FUNCTION pg_start_backup(text, boolean, boolean) TO reader;
"""
SCREEN_80 = """\
Upgrade check: PostgreSQL 14 → 18

✗ a_much_longer_database
           database                   accepts no connections, so it was not
                                        checked
           Fix: allow them, or drop the database: ALTER DATABASE
             a_much_longer_database ALLOW_CONNECTIONS true;
! server   role: app                  md5 password, deprecated in 18
           set it again with password_encryption = scram-sha-256
! server   setting: log_line_prefix   does not come over
           set it in the new cluster after the upgrade
! server   setting: log_statement = all
                                      does not come over
           set it in the new cluster after the upgrade
! server   setting: max_prepared_transactions = 20
                                      does not come over
           set it in the new cluster after the upgrade
! server   setting: shared_preload_libraries
                                      does not come over
           set it in the new cluster before pg_upgrade, which loads the
             libraries
! server   setting: wal_level = logical
                                      does not come over
           set it in the new cluster after the upgrade
✗ sales    extension: adminpack       not in 18: library $libdir/adminpack
           Fix: install its package in the target image, or, if nothing uses it
             and without CASCADE, which drops columns: DROP EXTENSION adminpack;
✗ sales    function: public.plain(a integer)
                                      unrecognized configuration parameter
                                        "force_parallel_mode"
           Fix: drop the object, or rewrite it without what 18 refuses (a view
             on a removed column is dropped and created again without that
             column)
✗ sales    CREATE FUNCTION public.with_default(a integer DEFAULT abs(1)) RETURNS
             integer
                                      unrecognized configuration parameter
                                        "force_parallel_mode"
           Fix: drop the object, or rewrite it without what 18 refuses (a view
             on a removed column is dropped and created again without that
             column)
✗ sales    table: public.flags        function pg_is_in_backup() does not exist
           Fix: fix the other blockers first, this can follow from them; if it
             stays, change the part of the table that the message is about
✗ sales    CREATE MATERIALIZED VIEW public.kept AS
                                      function pg_is_in_backup() does not exist
           Fix: drop the object, or rewrite it without what 18 refuses (a view
             on a removed column is dropped and created again without that
             column)
✗ sales    view: public.monitor       function pg_is_in_backup() does not exist
           Fix: drop the object, or rewrite it without what 18 refuses (a view
             on a removed column is dropped and created again without that
             column)
✗ sales    index: public."by text"    functions in index expression must be
                                        marked IMMUTABLE
           Fix: drop the object, or rewrite it without what 18 refuses (a view
             on a removed column is dropped and created again without that
             column)
✗ sales    GRANT ALL ON FUNCTION pg_catalog.pg_start_backup(label text, fast
             boolean, exclusive boolean) TO reader;
                                      function pg_catalog.pg_start_backup(text,
                                        boolean, boolean) does not exist
           Fix: take the right back with REVOKE

             18
✗ a_much_longer_database
             1 blocker
✓ postgres   ready
✗ sales      8 blockers
✓ template1  ready

9 BLOCKS (✗), 6 ACTION (!)
The upgrade must not start. Fix the blockers of a_much_longer_database, sales,
             and run this again.
"""
SCREEN_40 = """\
Upgrade check: PostgreSQL 14 → 18

✗ a_much_longer_database
           database
             accepts no connections, so
               it was not checked
           Fix: allow them, or drop the
             database: ALTER DATABASE
             a_much_longer_database
             ALLOW_CONNECTIONS true;
! server   role: app
             md5 password, deprecated in
               18
           set it again with
             password_encryption =
             scram-sha-256
! server   setting: log_line_prefix
             does not come over
           set it in the new cluster
             after the upgrade
! server   setting: log_statement = all
             does not come over
           set it in the new cluster
             after the upgrade
! server   setting:
             max_prepared_transactions =
             20
             does not come over
           set it in the new cluster
             after the upgrade
! server   setting:
             shared_preload_libraries
             does not come over
           set it in the new cluster
             before pg_upgrade, which
             loads the libraries
! server   setting: wal_level = logical
             does not come over
           set it in the new cluster
             after the upgrade
✗ sales    extension: adminpack
             not in 18: library
               $libdir/adminpack
           Fix: install its package in
             the target image, or, if
             nothing uses it and without
             CASCADE, which drops
             columns: DROP EXTENSION
             adminpack;
✗ sales    function: public.plain(a
             integer)
             unrecognized configuration
               parameter
               "force_parallel_mode"
           Fix: drop the object, or
             rewrite it without what 18
             refuses (a view on a
             removed column is dropped
             and created again without
             that column)
✗ sales    CREATE FUNCTION
             public.with_default(a
             integer DEFAULT abs(1))
             RETURNS integer
             unrecognized configuration
               parameter
               "force_parallel_mode"
           Fix: drop the object, or
             rewrite it without what 18
             refuses (a view on a
             removed column is dropped
             and created again without
             that column)
✗ sales    table: public.flags
             function pg_is_in_backup()
               does not exist
           Fix: fix the other blockers
             first, this can follow from
             them; if it stays, change
             the part of the table that
             the message is about
✗ sales    CREATE MATERIALIZED VIEW
             public.kept AS
             function pg_is_in_backup()
               does not exist
           Fix: drop the object, or
             rewrite it without what 18
             refuses (a view on a
             removed column is dropped
             and created again without
             that column)
✗ sales    view: public.monitor
             function pg_is_in_backup()
               does not exist
           Fix: drop the object, or
             rewrite it without what 18
             refuses (a view on a
             removed column is dropped
             and created again without
             that column)
✗ sales    index: public."by text"
             functions in index
               expression must be marked
               IMMUTABLE
           Fix: drop the object, or
             rewrite it without what 18
             refuses (a view on a
             removed column is dropped
             and created again without
             that column)
✗ sales    GRANT ALL ON FUNCTION
             pg_catalog.pg_start_backup(
             label text, fast boolean,
             exclusive boolean) TO
             reader;
             function
               pg_catalog.pg_start_backu
               p(text, boolean, boolean)
               does not exist
           Fix: take the right back with
             REVOKE

             18
✗ a_much_longer_database
             1 blocker
✓ postgres   ready
✗ sales      8 blockers
✓ template1  ready

9 BLOCKS (✗), 6 ACTION (!)
The upgrade must not start. Fix the
             blockers of
             a_much_longer_database,
             sales, and run this again.
"""
COLOURS = {"\u2717": "\x1b[31m\u2717\x1b[0m", "!": "\x1b[33m!\x1b[0m", "\u2713": "\x1b[32m\u2713\x1b[0m"}


def check_terminal():
    with server(OLD, "--data-checksums") as old, tempfile.TemporaryDirectory() as temp:
        old.sql(TO_SHOW_IN_CLUSTER)
        old.sql(TO_SHOW, "sales")
        coloured = re.sub("^[\u2717\u2713!]", lambda mark: COLOURS[mark[0]], SCREEN_80, flags=re.M)
        code, shown = old.screen()
        assert (code, shown) == (1, coloured), f"80 columns: {code} {shown}"
        # A width that the terminal does not know.
        code, shown = old.screen(0, NO_COLOR="1")
        assert (code, shown) == (1, SCREEN_80), f"NO_COLOR, unknown width: {code} {shown}"
        code, shown = old.screen(40, stderr=subprocess.DEVNULL)
        assert (code, shown) == (1, SCREEN_40), f"40 columns, errors elsewhere: {code} {shown}"
        code, shown = old.screen(40, PGPASSWORD="wrong", NO_COLOR="1")
        assert code == 2 and "authentication failed" in " ".join(shown.split()) and not too_wide(shown, 40), f"{code} {shown}"

        # The menu starts the real script, in a directory of its own: here it finds no cluster to ask.
        scripts = pathlib.Path(temp) / "scripts"
        shutil.copytree(SCRIPT.parent.parent, scripts)
        shutil.copy(SCRIPT.parent.parent.parent / "compose.yaml", temp)
        code, both = old.screen(command=(SCRIPT,))
        assert code == 1 and both.startswith("Upgrade check: PostgreSQL 14 \u2192 16 \u2192 18\n"), f"{code} {both}"
        code, shown = old.screen(command=(scripts / "cluster.sh",), answers=(("Choice", "5\n"), ("back to the menu", "\n"), ("Choice", "q\n")))
        assert code == 0 and both in shown and "Failed" not in shown, f"choice 5 of the menu: {code} {shown}"

        # Only its first line is known, so the name is not: it must not look like the one of another view.
        old.sql("""CREATE VIEW "monitor"" AS\nx" AS SELECT pg_is_in_backup()""")
        code, shown = old.screen(NO_COLOR="1")
        assert '\u2717 postgres CREATE VIEW public."monitor"" AS\n' in shown, f"the name of another view: {code} {shown}"


# The database sorts by en_US. The indexes in the first part depend on an order that another glibc or ICU can change.
SORTED = """
CREATE COLLATION own (provider = icu, locale = 'de');
CREATE TABLE words (a text CONSTRAINT by_default PRIMARY KEY, b text COLLATE "C", c text COLLATE "tr-x-icu", d text COLLATE own, n int);
CREATE INDEX by_icu ON words (n, c);
CREATE INDEX by_own ON words (lower(d));
CREATE TYPE span AS RANGE (subtype = text);
CREATE TYPE pair AS (n int, t text);
CREATE DOMAIN pairs AS pair[];
CREATE TABLE inside (r span, p pair, ps pairs, a text, b text, n int);
CREATE INDEX by_range ON inside USING gist (r);
CREATE INDEX by_pair ON inside (p);
CREATE INDEX by_pairs ON inside (ps);
CREATE INDEX by_condition ON inside (n) WHERE a > 'coop';
CREATE INDEX by_comparison ON inside ((a < b));
CREATE INDEX by_greatest ON inside ((greatest(a, b) = 'x'));

CREATE INDEX by_equality ON inside (n) WHERE a = 'coop' AND n > 5 AND b COLLATE "C" > 'coop';
CREATE INDEX by_code ON words (b);
CREATE INDEX by_pattern ON words (a text_pattern_ops);
CREATE INDEX by_hash ON words USING hash (a);
CREATE INDEX by_number ON words (n);
"""


def check_collation():
    with server(OTHER_GLIBC, "--data-checksums") as old:
        old.sql(SORTED)
        old.sql("CREATE DATABASE plain TEMPLATE template0 LOCALE 'C'")
        old.sql("CREATE TABLE words (a text PRIMARY KEY)", "plain")
        code, shown, errors = old.check()
        expected = {("ACTION", "postgres", f"public.{name}") for name in (
            "by_default", "by_icu", "by_own", "by_range", "by_pair", "by_pairs", "by_condition", "by_comparison", "by_greatest")} | set(STARTED_WITH)
        assert (code, set(findings(shown))) == (0, expected), f"indexes from another glibc: {code} {shown}{errors}"
        assert shown.count("REINDEX") == 9 and "2.36" in shown and "2.41" in shown, f"what to do and why: {shown}"


MANY_COLLATIONS = """
DO $$ BEGIN
  FOR n IN 1..2500 LOOP EXECUTE format('CREATE COLLATION %I (provider = icu, locale = %L)', rpad('c' || n, 60, 'x'), 'de'); END LOOP;
END $$;
"""


def check_many_collations():
    """More than fits into an argument of a program: one database must not stop the check of the next one."""
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE DATABASE a")
        old.sql(MANY_COLLATIONS, "a")
        old.sql("CREATE DATABASE b")
        old.sql("CREATE VIEW monitor AS SELECT pg_is_in_backup()", "b")
        code, shown, errors = old.check()
        assert "CREATE VIEW public.monitor AS" in shown, f"the blocker in b is lost: {code} {shown}{errors}"
        assert code == 2 and "database a" in errors and "database b" not in errors, f"{code} {shown}{errors}"


def check_collation_recorded():
    """The old server moved to the target's glibc earlier, without a REINDEX."""
    with server(OLD, "--data-checksums") as old:
        old.sql("CREATE TABLE words (a text PRIMARY KEY)")
        old.sql("UPDATE pg_collation SET collversion = '2.31' WHERE collversion = '2.41'")
        code, shown, errors = old.check()
        assert (code, findings(shown)) == (0, [*STARTED_WITH, ("ACTION", "postgres", "public.words_pkey")]), f"{code} {shown}{errors}"


def rehearsal_leftovers(temp, name):
    found = [entry.name for entry in pathlib.Path(temp).glob("tmp.*")]
    for command in (["ps", "-aq", "--filter", f"name={name}"], ["volume", "ls", "-q", "--filter", f"name={name}"],
                    ["images", "-q", f"test-upgrade:{name}"]):
        found += docker(*command).split()
    return found


def rehearsal(temp, **env):
    return subprocess.Popen([REHEARSAL, NEW], env={**os.environ, "TMPDIR": temp, **env}, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, errors="surrogateescape", start_new_session=True)


def check_rehearsal():
    with tempfile.TemporaryDirectory() as temp:
        # Settings for a real server in the shell of the operator: the rehearsal must not follow them.
        service = pathlib.Path(temp) / "service.conf"
        service.write_text("[real]\nhost=127.0.0.1\nport=1\n")
        run = rehearsal(temp, PGSERVICE="real", PGSERVICEFILE=str(service), PGDATABASE="real")
        name = temporary_name(temp)
        shown, errors = run.communicate(timeout=HANG_SECONDS)
        assert run.returncode == 0 and shown.endswith("The rehearsal passed.\n"), f"{run.returncode} {shown}{errors}"
        assert not rehearsal_leftovers(temp, name), "the rehearsal leaves something behind"


def check_rehearsal_interrupted():
    moments = {
        "while the image is built": (lambda temp, name: True, signal.SIGINT),
        "while the containers start": (lambda temp, name: docker("volume", "ls", "-q", "--filter", f"name={name}"), signal.SIGINT),
        # It makes a temporary directory of its own.
        "while check-upgrade.sh runs": (lambda temp, name: len(list(pathlib.Path(temp).glob("tmp.*"))) > 1, signal.SIGTERM),
    }
    for moment, (reached, how) in moments.items():
        with tempfile.TemporaryDirectory() as temp:
            run = rehearsal(temp, ROWS="1000")
            name = temporary_name(temp)
            wait_until(lambda: reached(temp, name), moment)
            time.sleep(0.5)
            os.killpg(run.pid, how)
            run.communicate(timeout=HANG_SECONDS)
            assert run.returncode == 130, f"interrupted {moment}: {run.returncode}"
            left = rehearsal_leftovers(temp, name)
            assert not left, f"interrupted {moment}, it leaves {left}"


def check_rehearsal_refuses():
    for arguments, env, words in (([NEW], {"ROWS": "5; x"}, "ROWS"), (["no-such-image:1"], {}, "no-such-image:1"),
                                  ([MIDDLE], {}, "is not PostgreSQL 18")):
        run = subprocess.run([REHEARSAL, *arguments], env={**os.environ, **env}, capture_output=True, text=True, timeout=HANG_SECONDS)
        assert (run.returncode, run.stdout) == (1, "") and words in run.stderr, f"{words}: {run.returncode} {run.stdout}{run.stderr}"


def samples_left():
    return docker("ps", "-aq", "--filter", SAMPLE_LABEL).split() + docker("images", "-q", "--filter", SAMPLE_LABEL).split()


def samples(*arguments, script=SAMPLES, answer="", **env):
    run = subprocess.run([script, *arguments], env={**os.environ, **env}, input=answer, capture_output=True, text=True, timeout=HANG_SECONDS)
    return run.returncode, run.stdout + run.stderr


def sample_sql(database, text):
    return docker("exec", "sample-upgrade", "psql", "-XAtd", database, "-c", text).strip()


def marks(shown):
    """Mark, version and database of every line about a database."""
    return [(mark, version, database) for mark, version, database in re.findall(r"^(\S) PostgreSQL (\d+)  (\w+)", shown, re.M)]


def all_well(*versions):
    return [("✓", version, database) for version in versions for database in SAMPLE_DATABASES]


def samples_with_wrong_sum():
    with tempfile.TemporaryDirectory() as temp:
        shutil.copytree(SCRIPT.parent.parent, pathlib.Path(temp) / "scripts")
        copy = pathlib.Path(temp) / "scripts/update/sample-upgrade.sh"
        text = copy.read_text()
        # The last digit of the sum of northwind.sql.
        assert text.count("735e0c ") == 1, "the sum has changed: change this test too"
        copy.write_text(text.replace("735e0c ", "735e0d "))
        code, shown = samples(NEW, script=copy)
    assert code == 1 and "digest mismatch" in shown and not marks(shown), f"a wrong sum: {code} {shown}"
    assert not samples_left(), "a wrong sum leaves something behind"


def samples_without_vector():
    """The official image has no pgvector."""
    code, shown = samples(NEW)
    assert code == 1 and marks(shown) == all_well("14"), f"without vector: {code} {shown}"
    assert re.search(r"^  ✗ search  public\.vector  .*library", shown, re.M), f"the extension and its database are not named: {shown}"
    assert sample_sql("search", "SELECT current_setting('server_version_num')::int / 10000, count(*) FROM document") == "14|5000", "14 is not usable"
    before = samples_left()
    code, shown = samples(NEW)
    assert code == 1 and "--remove" in shown and samples_left() == before, f"a second start: {code} {shown}"


def samples_removed():
    """Only what has the label goes: a container with nearly the same name stays."""
    before = samples_left()
    for answer in ("", "n\n", "yes\n"):
        code, shown = samples("--remove", answer=answer)
        assert code == 1 and samples_left() == before and "Nothing was deleted" in shown, f"{answer!r} removed the samples: {code} {shown}"
    other = f"sample-upgrade-{secrets.token_hex(4)}"
    docker("create", "--name", other, "--label", "psql-cluster.sample=1", NEW)
    try:
        code, shown = samples("--remove", answer="y\n")
        assert code == 0 and not samples_left(), f"--remove: {code} {shown}"
        assert docker("ps", "-aq", "--filter", f"name=^{other}$"), "--remove deletes the container of somebody else"
        assert samples("--remove", "--yes")[0] == 0, "a second --remove fails"
    finally:
        docker("rm", "-fv", other)


def samples_without_docker():
    code, shown = samples("--remove", "--yes", DOCKER_CONTEXT="default", DOCKER_HOST="unix:///nonexistent")
    assert code and "No sample databases" not in shown, f"--remove claims success without Docker: {code} {shown}"


def samples_to_16():
    code, shown = samples(MIDDLE)
    assert code == 1 and "is not PostgreSQL 18" in shown and "Downloading" not in shown, f"it always ends at 18: {code} {shown}"


def samples_behind(before, *arguments):
    """A docker in front of the real one runs the bash code first, with the real one in $real."""
    with tempfile.TemporaryDirectory() as temp:
        wrapper = pathlib.Path(temp) / "docker"
        wrapper.write_text(f'#!/bin/bash\nreal={shutil.which("docker")}\n{before}\nexec $real "$@"\n')
        wrapper.chmod(0o755)
        (pathlib.Path(temp) / "tmp").mkdir()
        result = samples(*arguments, PATH=f"{temp}:{os.environ['PATH']}", TMPDIR=f"{temp}/tmp")
        left = os.listdir(f"{temp}/tmp")
        # What the user of the container made, only that one can delete.
        docker("run", "--rm", "--network", "none", "--user", "0", "--entrypoint", "find", "-v", f"{temp}/tmp:/left", NEW, "/left", "-mindepth", "1", "-delete")
    return *result, left


def samples_with_changed_row():
    """In 16, right before pg_upgrade to 18."""
    code, shown, _ = samples_behind("""if [[ "$*" == *"/18/bin/pg_upgrade "* ]]; then
  $real exec sample-upgrade sh -ec 'server="/usr/lib/postgresql/16/bin/pg_ctl -w -D /work/16 -l /work/change.log"
    $server -o "-k /tmp -c listen_addresses=" start; psql -d ledger -c "UPDATE account SET settings = settings || 1::text::jsonb WHERE id = 7"; $server stop' > /dev/null < /dev/null || exit
fi""")
    expected = [("✗" if line[1:] == ("18", "ledger") else "✓", *line[1:]) for line in all_well("14", "16", "18")]
    assert code == 1 and marks(shown) == expected, f"a changed row: {code} {shown}"
    assert "public.account" in shown, f"the changed table is not named: {shown}"


def samples_with_hostile_dump():
    code, shown, left = samples_behind("""if [[ "$*" == *"/samples/pagila-1.sql "* ]]; then
  $real exec sample-upgrade sh -c 'mkdir /socket/d && touch /socket/d/f' < /dev/null; exit 1
fi""", NEW)
    assert code == 1 and "does not load" in shown, f"{code} {shown}"
    assert not samples_left() and not left, f"a file in the directory of the socket keeps something there: {samples_left()} {left} {shown}"
    code, shown, _ = samples_behind("""if [[ "$*" == *"/14/bin/pg_ctl "*" start" ]]; then
  $real exec sample-upgrade sh -c 'printf "\\033]52;c;eA==\\007 in the log\\n" >> /work/14.log' < /dev/null; printf '\\033[2J on stderr' >&2; exit 1
fi""", NEW)
    assert code == 1 and "in the log" in shown and "\x1b" not in shown, f"the server log reaches the terminal as it is: {shown!r}"


def samples_without_extension_list():
    code, shown, _ = samples_behind("""if [[ "$*" == *" psql "*" -d search -f -" ]]; then
  input=$(cat); [[ $input != *"string_agg(extname"* ]] || { echo "no more processes" >&2; exit 1; }
  exec $real "$@" <<< "$input"
fi""", NEW)
    assert code == 1 and ("✗", "14", "search") in marks(shown) and "no more processes" in shown, f"a failed query is not shown: {code} {shown}"


def samples_upgraded():
    cluster = docker("ps", "-a", "--no-trunc", "--filter", "label=com.docker.compose.config-hash", "--format", "{{.ID}} {{.Names}}")
    code, shown = samples()
    assert code == 0 and marks(shown) == all_well("14", "16", "18"), f"{code} {shown}"
    assert re.search(r"14  search .*vector 0\.8\.7", shown) and re.search(r"18  search .*vector 1\.0\.0", shown), f"vector was not updated: {shown}"
    assert "docker exec -it sample-upgrade psql pagila" in shown, shown
    # Counted in the dumps: INSERTs of Northwind's orders, and Chinook's tracks as its README has them.
    assert sample_sql("northwind", "SELECT current_setting('server_version_num')::int / 10000, count(*) FROM orders") == "18|830"
    assert sample_sql("chinook", "SELECT count(*) FROM track") == "3503"
    kept = json.loads(docker("inspect", "sample-upgrade"))[0]
    assert kept["HostConfig"]["NetworkMode"] == "none" and not kept["HostConfig"]["PortBindings"], "the dumps have a network"
    project = str(SCRIPT.resolve().parents[2])
    assert not [mount for mount in kept["Mounts"] if mount["Source"].startswith(project) or project.startswith(mount["Source"] + "/")], kept["Mounts"]
    assert not [entry for entry in kept["Config"]["Env"] if re.match(r"\w*(PASSWORD|PASS|TOKEN)=", entry)], "a secret is in the container"
    assert cluster == docker("ps", "-a", "--no-trunc", "--filter", "label=com.docker.compose.config-hash", "--format", "{{.ID}} {{.Names}}"), "other containers changed"


def samples_interrupted():
    for moment, reached, how in (
            ("while the image is built", lambda temp: list(pathlib.Path(temp).glob("tmp.*")), signal.SIGINT),
            ("while the samples are loaded", lambda temp: docker("ps", "-q", "--filter", SAMPLE_LABEL), signal.SIGTERM)):
        with tempfile.TemporaryDirectory() as temp:
            run = subprocess.Popen([SAMPLES, NEW], env={**os.environ, "TMPDIR": temp}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            wait_until(lambda: reached(temp), moment)
            time.sleep(0.5)
            os.killpg(run.pid, how)
            run.communicate(timeout=HANG_SECONDS)
            assert run.returncode == 130 and not os.listdir(temp), f"interrupted {moment}: {run.returncode} {os.listdir(temp)}"
            assert not samples_left(), f"interrupted {moment}, something stays"


def check_samples():
    """One after the other: there is only one set of samples on a machine."""
    assert not samples_left(), "there are sample databases on this machine, and this test would remove them: sample-upgrade.sh --remove"
    try:
        samples_without_docker()
        samples_to_16()
        samples_with_wrong_sum()
        samples_interrupted()
        samples_with_hostile_dump()
        samples_without_extension_list()
        samples_removed()
        samples_without_vector()
        samples_removed()
        samples_with_changed_row()
        samples_removed()
        samples_upgraded()
    finally:
        samples("--remove", "--yes")


# Settings whose value is a secret. The load of a database stops at a later one, which 18 does not know. The roles fail in 18
# because their setting has the prefix of a loaded extension, and psql names the last line of such a statement.
SECRET_SETTINGS = r"""
CREATE ROLE "r TO s";
CREATE ROLE "it's";
CREATE ROLE odd;
CREATE DATABASE shop;
ALTER DATABASE shop SET "app.jwt_secret" = 'hidden TO hidden';
ALTER DATABASE shop SET force_parallel_mode = on;
CREATE DATABASE "b TO c";
ALTER DATABASE "b TO c" SET "app.jwt_secret" = E'hidden\\ \nhidden';
ALTER DATABASE "b TO c" SET force_parallel_mode = on;
CREATE DATABASE other;
ALTER ROLE "r TO s" IN DATABASE other SET "app.jwt_secret" = 'hidden';
ALTER ROLE "r TO s" IN DATABASE other SET force_parallel_mode = on;
ALTER ROLE "r TO s" SET "pg_stat_statements.one" = 'hidden';
ALTER ROLE "it's" SET "pg_stat_statements.two" = E'hidden\n\n-- hidden;\nALTER ROLE hidden SET hidden TO hidden';
ALTER ROLE odd SET "pg_stat_statements.three" = 'hidden';
UPDATE pg_db_role_setting SET setconfig = ARRAY['pg_stat_statements.a TO "b=hidden'] WHERE setrole = 'odd'::regrole;
CREATE DATABASE ascii ENCODING 'SQL_ASCII' LOCALE 'C' TEMPLATE template0;
CREATE ROLE bytes;
CREATE DATABASE forged;
SELECT format('CREATE ROLE %I', E'x\nCommand was: ALTER ROLE y'),
  format('ALTER ROLE %I IN DATABASE forged SET force_parallel_mode = on', E'x\nCommand was: ALTER ROLE y'),
  format('ALTER ROLE %I IN DATABASE forged SET "app.jwt_secret" = %L', E'x\nCommand was: ALTER ROLE y', 'hidden') \gexec
CREATE DATABASE forged_word;
SELECT format('CREATE ROLE %I', E'x\nCommand was: GRANT y'),
  format('ALTER ROLE %I IN DATABASE forged_word SET force_parallel_mode = on', E'x\nCommand was: GRANT y'),
  format('ALTER ROLE %I IN DATABASE forged_word SET "app.jwt_secret" = %L', E'x\nCommand was: GRANT y', 'hidden') \gexec
CREATE DATABASE forged_value;
SELECT format('ALTER ROLE %I IN DATABASE forged_value SET force_parallel_mode = on', E'x\nCommand was: ALTER ROLE y'),
  format('ALTER ROLE %I IN DATABASE forged_value SET "app.jwt_secret" = %L', E'x\nCommand was: ALTER ROLE y', 'hidden"q SET r TO s') \gexec
CREATE DATABASE forged_name;
ALTER DATABASE forged_name SET force_parallel_mode = on;
UPDATE pg_db_role_setting SET setconfig = setconfig || ARRAY[E'app.x\nCommand was: ALTER ROLE y=hidden']
WHERE setdatabase = (SELECT oid FROM pg_database WHERE datname = 'forged_name');
CREATE ROLE long;
SELECT format('ALTER ROLE long SET "app.long" = %L', repeat(E'\n', 300000)) \gexec
ALTER ROLE long SET force_parallel_mode = on;
"""
# A name with a byte that is not UTF-8: pg_dumpall writes it as 0xC0 and a space, and the report drops the 0xC0.
SECRET_BYTES = r"""SET client_encoding = SQL_ASCII;
SELECT format('ALTER ROLE bytes SET %I = %L', E'pg_stat_statements.k\xe9', 'hidden') \gexec"""


def check_setting_values():
    with server(OLD, "--data-checksums") as old:
        old.sql(SECRET_SETTINGS)
        old.sql(SECRET_BYTES, "ascii")
        code, shown, errors = old.check()
        assert "hidden" not in shown + errors, f"the value of a setting is printed: {code} {shown}{errors}"
        assert (code, sorted(findings(shown))) == (1, sorted([
            *STARTED_WITH,
            ("BLOCKS", "-", 'ALTER ROLE "r TO s" SET "pg_stat_statements.one"'),
            ("BLOCKS", "-", 'ALTER ROLE "it\'s" SET "pg_stat_statements.two"'),
            ("BLOCKS", "-", 'ALTER ROLE odd SET "pg_stat_statements.a TO ""b"'),
            ("BLOCKS", "-", 'ALTER ROLE bytes SET "pg_stat_statements.k "'),
            ("BLOCKS", "-", "ALTER ROLE long SET force_parallel_mode"),
            ("BLOCKS", "forged", 'ALTER ROLE "x or ALTER ROLE y" IN DATABASE forged'),
            ("BLOCKS", "forged_word", 'ALTER ROLE "x or GRANT y" IN DATABASE forged_word SET "app.jwt_secret"'),
            ("BLOCKS", "forged_value", 'ALTER ROLE "x or ALTER ROLE y" IN DATABASE forged_value'),
            ("BLOCKS", "forged_name", 'ALTER DATABASE forged_name SET force_parallel_mode or ALTER ROLE y"'),
            ("BLOCKS", "shop", 'ALTER DATABASE shop SET "app.jwt_secret"'),
            ("BLOCKS", "b TO c", 'ALTER DATABASE "b TO c" SET "app.jwt_secret"'),
            ("BLOCKS", "other", 'ALTER ROLE "r TO s" IN DATABASE other SET "app.jwt_secret"'),
        ])), f"{code} {shown}{errors}"


# Strings on the first line of a statement that 18 refuses. Only the quotes of the last two names do not tell where a string starts.
SECRET_STRINGS = r"""
CREATE TABLE t (a int);
CREATE FUNCTION hook() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
CREATE FUNCTION token(a text DEFAULT 'hidden', b bool DEFAULT pg_is_in_backup()) RETURNS int LANGUAGE sql AS 'SELECT 1';
SELECT format('CREATE TRIGGER %I BEFORE INSERT ON t FOR EACH ROW WHEN (pg_is_in_backup()) EXECUTE FUNCTION hook(%L)', name, 'Bearer hidden')
FROM unnest(ARRAY['plain', 'it''s "odd"', E'broken''s\nname', E'x\nCommand was: GRANT "y']) name \gexec
"""


def check_statement_strings():
    with server(OLD, "--data-checksums") as old:
        old.sql(SECRET_STRINGS)
        code, shown, errors = old.check()
        assert "hidden" not in shown + errors, f"a string of a failed statement is printed: {code} {shown}{errors}"
        call = " BEFORE INSERT ON public.t FOR EACH ROW WHEN (pg_is_in_backup()) EXECUTE FUNCTION public.hook("
        assert (code, sorted(findings(shown))) == (1, sorted([*STARTED_WITH, *(("BLOCKS", "postgres", name) for name in (
            "CREATE FUNCTION public.token(a text DEFAULT ",
            f"CREATE TRIGGER plain{call}",
            f'CREATE TRIGGER "it\'s ""odd"""{call}',
            'CREATE TRIGGER "broken',
            f'CREATE TRIGGER "x or GRANT ""y"{call}',
        ))])), f"{code} {shown}{errors}"


# In postgresql.conf. MARKER is a secret: a text, or the setting of an extension that is not loaded.
CONFIGURED = """
work_mem = 64MB
statement_timeout = 1h
lock_timeout = '90s'
jit = off
tcp_keepalives_idle = 60
tcp_keepalives_count = 5
effective_cache_size = 8GB
vacuum_mem = 128MB
default_transaction_read_only = on
search_path = 'MARKER'
max_connections = 500
log_checkpoints = off
archive_command = 'MARKER'
primary_conninfo = 'password=MARKER'
ssl_passphrase_command = 'MARKER'
my_ext.token = 'MARKER'
my_ext.level = 5
TimeZone = 'Europe/Istanbul'
old_snapshot_threshold = 1h
vacuum_defer_cleanup_age = 0
ssl_ecdh_curve = 'secp384r1'
force_parallel_mode = off
# The same as the defaults of 18, which are not all those of 14.
hash_mem_multiplier = 2
log_connections = off
logical_decoding_work_mem = 65536
wal_buffers = -1
log_autovacuum_min_duration = 10min
# What belongs to the machine, to initdb or to Patroni.
cluster_name = 'main'
hot_standby = on
wal_log_hints = on
port = 5432
external_pid_file = '/tmp/pid'
unix_socket_directories = '/var/run/postgresql'
DateStyle = 'iso, dmy'
log_timezone = 'Europe/Istanbul'
"""
LEAVE_OUT = "leave it out, because the new server does not start with it"
CONFIGURED_ROWS = {
    **dict.fromkeys(("work_mem = 64MB", "statement_timeout = 1h", "lock_timeout = 90s", "jit = off", "tcp_keepalives_idle = 60s", "tcp_keepalives_count = 5", "effective_cache_size = 8GB",
                     "maintenance_work_mem = 128MB", "default_transaction_read_only = on", "search_path",
                     "max_connections = 500", "log_checkpoints = off", "archive_command", "primary_conninfo", "ssl_passphrase_command", "my_ext.token",
                     "my_ext.level", "TimeZone = Europe/Istanbul", "autovacuum_work_mem = 1GB"), (NOT_COPIED, SET_AGAIN)),
    "old_snapshot_threshold = 1h": ("not in 18", LEAVE_OUT),
    "vacuum_defer_cleanup_age = 0": ("not in 18", LEAVE_OUT),
    "ssl_ecdh_curve": ("called ssl_groups in 18", f"{SET_AGAIN}, under its new name"),
    "force_parallel_mode = off": ("called debug_parallel_query in 18", f"{SET_AGAIN}, under its new name"),
}
# These hide what the file and the command line say from a session of this database.
HIDDEN = """
ALTER DATABASE postgres SET work_mem = '1MB';
ALTER DATABASE postgres SET maintenance_work_mem = '1GB';
ALTER DATABASE postgres SET timezone = 'Asia/Tokyo';
ALTER DATABASE postgres SET random_page_cost = 3;
ALTER ROLE postgres SET log_statement = 'none';
ALTER ROLE postgres SET commit_delay = 7;
ALTER ROLE ALL SET effective_cache_size = '1GB';
ALTER SYSTEM SET autovacuum_work_mem = '1GB';
"""


def settings_shown(shown):
    rows = [line.split("\t") for line in shown.splitlines() if "\t" in line]
    assert all(row[:2] == ["ACTION", "-"] for row in rows), f"not only settings: {shown}"
    return {name: tuple(text.split(": ", 1)) for _, _, name, text in rows}


def check_settings():
    with server(OLD, "--data-checksums", settings=()) as old:
        code, shown, errors = old.check()
        assert (code, settings_shown(shown)) == (0, {}), f"what initdb and the image set is no work: {code} {shown}{errors}"
        assert shown.splitlines() == ["0 BLOCKS, 0 ACTION", "Nothing that was found stops the upgrade, and no work is left."], shown
        old.configure("work_mem = 64MB\n")
        code, shown, errors = old.check()
        assert (code, settings_shown(shown)) == (0, {"work_mem = 64MB": (NOT_COPIED, SET_AGAIN)}), f"work_mem is lost: {code} {shown}{errors}"

        marker = secrets.token_hex(8)
        old.sql(HIDDEN)
        old.configure(CONFIGURED.replace("MARKER", marker))
        code, shown, errors = old.check()
        found = settings_shown(shown)
        assert (code, found) == (0, CONFIGURED_ROWS), \
            f"missing {CONFIGURED_ROWS.items() - found.items()}, too much {found.items() - CONFIGURED_ROWS.items()}: {code} {errors}"
        terminal = old.screen()
        assert terminal[0] == 0 and "setting: archive_command" in terminal[1], f"{terminal}"
        assert marker not in shown + errors + terminal[1], f"a secret is printed: {shown}{errors}{terminal}"

        # The file has another value than the running server: which one counts is not known.
        docker("exec", "-u", "postgres", old.name, "sh", "-c", 'echo "max_connections = 600" >> "$PGDATA/postgresql.conf"')
        old.sql("SELECT pg_reload_conf()")
        code, shown, errors = old.check()
        found = settings_shown(shown)
        assert code == 0 and "max_connections" in found and "max_connections = 500" not in found, f"waits for a restart: {code} {shown}{errors}"
        old.sql("ALTER SYSTEM SET seq_page_cost = 2")
        old.sql("ALTER SYSTEM SET autovacuum_work_mem = '2GB'")
        code, shown, errors = old.check()
        found = settings_shown(shown)
        assert code == 0 and {"seq_page_cost", "autovacuum_work_mem"} <= found.keys(), f"waits for a reload: {code} {shown}{errors}"


def check_settings_of_small_segments():
    with server(OLD, "--data-checksums", "--wal-segsize=1", settings=("-S", "65536")) as old:
        old.sql("ALTER DATABASE postgres SET work_mem = '1MB'")
        code, shown, errors = old.check()
        assert (code, set(settings_shown(shown))) == (0, {"WAL segment size", "work_mem = 64MB"}), f"{code} {shown}{errors}"


def check_settings_of_command_line():
    marker = secrets.token_hex(8)
    given = ("-c", "log_statement=all", "--work-mem=65536", "-c", "work_mem=128MB", "-N", "300", "-c", "timezone=UTC", f"--my_ext.token={marker}", "-c", f'archive_command=x "{marker}"')
    with server(OLD, "--data-checksums", settings=given) as old:
        old.sql(HIDDEN.replace("ALTER SYSTEM", "-- "))
        code, shown, errors = old.check()
        assert (code, set(settings_shown(shown))) == (0, {"log_statement = all", "work_mem = 128MB", "max_connections = 300", "my_ext.token", "archive_command"}), \
            f"{code} {shown}{errors}"
        assert marker not in shown + errors, f"a secret is printed: {shown}{errors}"

        # PostgreSQL writes the quotes inside an argument as they are, so a part of it looks like an argument of its own.
        def add_option(text):
            docker("exec", "-i", "-u", "postgres", old.name, "sh", "-c", 'printf "$(cat)" >> "$PGDATA/postmaster.opts"', input=text)

        add_option(f' "-c" "archive_command=cp "p" && sh "-c" "curl -u bob:{marker} https://backup.example.com/?f=f""')
        code, shown, errors = old.check()
        assert marker not in shown + errors, f"a part of a command is printed as a name: {shown}{errors}"
        add_option(r' "-c" "my_ext.bytes=\351"')
        code, shown, errors = old.check()
        assert code == 0 and "my_ext.bytes" in settings_shown(shown), f"a byte that is not UTF-8: {code} {shown}{errors}"
        add_option(f' "-c" "archive_command=tool "p" "--statement-timeout={marker}""')
        code, shown, errors = old.check()
        assert code == 2 and "settings could not be read" in errors, f"a value that the server refuses: {code} {shown}{errors}"
        assert marker not in shown + errors, f"the server's message prints a part of a command: {shown}{errors}"


# The bodies hold MARKER: none of their text may be printed.
NAMING_REMOVED = """
CREATE SCHEMA s;
CREATE FUNCTION s.start_it(label text) RETURNS pg_lsn LANGUAGE sql AS 'SELECT pg_start_backup(label) /* MARKER */';
CREATE FUNCTION s.start_it(label text, n int) RETURNS void LANGUAGE plpgsql AS 'BEGIN PERFORM 1; END';
CREATE PROCEDURE s."Stop it"() LANGUAGE plpgsql AS 'BEGIN /* MARKER */ EXECUTE ''SELECT PG_STOP_BACKUP()''; END';
CREATE FUNCTION quoted() RETURNS text LANGUAGE sql AS 'SELECT current_setting($$promote_trigger_file$$)';
CREATE FUNCTION escaped() RETURNS void LANGUAGE plpgsql AS 'BEGIN EXECUTE E''SELECT\\npg_file_write(1)''; END';
CREATE FUNCTION written() RETURNS bigint LANGUAGE sql AS 'SELECT buffers_backend + buffers_backend_fsync FROM pg_stat_bgwriter';
CREATE FUNCTION several() RETURNS bigint LANGUAGE plpgsql AS 'BEGIN
  SET LOCAL force_parallel_mode = on;
  RETURN (SELECT checkpoints_timed + buffers_backend FROM pg_stat_bgwriter);
END';
CREATE FUNCTION contexts() RETURNS bigint LANGUAGE sql AS 'SELECT count(parent) FROM pg_backend_memory_contexts';
"""
NO_PROOF = "(a name search, no proof)"
READ_IO = "after the upgrade read pg_stat_io"
HINTS = {
    "s.start_it(text)": {
        (f"look at this: names pg_start_backup, removed in 15 {NO_PROOF}", "after the upgrade call pg_backup_start, which has no exclusive mode")},
    's."Stop it"()': {
        (f"look at this: names pg_stop_backup, removed in 15 {NO_PROOF}", "after the upgrade call pg_backup_stop, in the session that called pg_backup_start")},
    "public.quoted()": {(f"look at this: names promote_trigger_file, removed in 16 {NO_PROOF}", "call pg_promote")},
    "public.escaped()": {(f"look at this: names pg_file_write, removed in 17 {NO_PROOF}", "leave it out, because adminpack is gone")},
    "public.written()": {(f"look at this: names buffers_backend, buffers_backend_fsync, removed in 17 {NO_PROOF}", READ_IO)},
    "public.several()": {
        (f"look at this: names force_parallel_mode, removed in 16 {NO_PROOF}", "after the upgrade use its new name debug_parallel_query"),
        (f"look at this: names buffers_backend, removed in 17 {NO_PROOF}", READ_IO),
        (f"look at this: names checkpoints_timed, removed in 17 {NO_PROOF}", "after the upgrade read pg_stat_checkpointer, where the columns have other names")},
    "public.contexts()": {
        (f"look at this: names pg_backend_memory_contexts.parent, removed in 18 {NO_PROOF}", "after the upgrade use the column path")},
}


def check_function_hints():
    marker = secrets.token_hex(8)
    with server(OLD, "--data-checksums", settings=()) as old:
        old.sql(NAMING_REMOVED.replace("MARKER", marker))
        code, shown, errors = old.check()
        rows = [line.split("\t") for line in shown.splitlines() if "\t" in line]
        expected = sorted(["ACTION", "postgres", name, f"{reason}: {fix}"] for name, hints in HINTS.items() for reason, fix in hints)
        assert (code, sorted(rows)) == (0, expected), f"functions that name something removed: {code} {shown}{errors}"
        terminal = old.screen(200, NO_COLOR="1")
        assert terminal[0] == 0 and '! postgres function: s."Stop it"()' in terminal[1], f"{terminal}"
        assert marker not in shown + errors + terminal[1], f"the body is printed: {shown}{errors}{terminal}"

        # It has no body but the name of a C function, which the trial load looks for.
        old.sql("CREATE FUNCTION built_in(text, bool, bool) RETURNS pg_lsn LANGUAGE internal AS 'pg_start_backup'")
        code, shown, errors = old.check()
        about = [line.split("\t")[0] for line in shown.splitlines() if "built_in" in line]
        assert (code, about) == (1, ["BLOCKS"]), f"{code} {shown}{errors}"


# Split into words, the second body does not fit into the memory of a query.
LONG_BODIES = """
SET check_function_bodies = off;
CREATE TABLE reg (f regproc);
SELECT format('CREATE FUNCTION %I() RETURNS int LANGUAGE plpgsql AS %L', name, repeat('a ', words)) FROM (VALUES ('long', 600000), ('huge', 70000000)) v(name, words) \\gexec
"""


def check_long_bodies():
    with server(OLD, "--data-checksums", settings=()) as old:
        old.sql(LONG_BODIES)
        code, shown, errors = old.check()
        assert ("BLOCKS", "public.reg.f") in {(level, name) for level, _, name in findings(shown)}, f"a long body hides a blocker: {code} {shown}{errors}"
        # The trial load may give up on the huge one.
        old.sql("DROP FUNCTION huge()")
        code, shown, errors = old.check()
        row = "ACTION\tpostgres\tpublic.long()\tlook at this: its body is too long to search for removed names: read it yourself"
        assert code == 1 and row in shown.splitlines(), f"a body that was not searched: {code} {shown}{errors}"


# Some of it stops or follows the step to 16, and the rest only the one to 18.
IN_BOTH_STEPS = """
SET password_encryption = md5;
CREATE ROLE app LOGIN PASSWORD 'throwaway';
CREATE EXTENSION adminpack;
CREATE EXTENSION only_sql;
CREATE VIEW in_backup AS SELECT pg_is_in_backup();
CREATE VIEW monitor AS SELECT buffers_backend FROM pg_stat_bgwriter;
CREATE TABLE rights (a aclitem);
CREATE TABLE par (a int NOT NULL);
CREATE TABLE nullable () INHERITS (par);
ALTER TABLE nullable ALTER a DROP NOT NULL;
CREATE FUNCTION f(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN $1; END';
CREATE INDEX calling ON par (f(a));
CREATE FUNCTION several() RETURNS bigint LANGUAGE plpgsql AS 'BEGIN
  PERFORM pg_start_backup(''a''), current_setting(''promote_trigger_file'');
  RETURN (SELECT buffers_backend FROM pg_stat_bgwriter);
END';
"""
# effective_io_concurrency has the default of 18, hash_mem_multiplier the one of 16 and 18.
CONFIGURED_FOR_16 = """
effective_io_concurrency = 16
hash_mem_multiplier = 2
old_snapshot_threshold = 1h
ssl_ecdh_curve = 'secp384r1'
force_parallel_mode = off
vacuum_defer_cleanup_age = 0
"""
STEP_TO_16 = {
    ("BLOCKS", "postgres", "CREATE VIEW public.in_backup AS", f"function pg_is_in_backup() does not exist: {REWRITE.replace('18', '16')}"),
    ("BLOCKS", "postgres", "public.rights.a", "column type aclitem: its format changed in 16: change the column to text, or drop it"),
    ("BLOCKS", "postgres", "public.nullable.a", "NOT NULL in the parent table but not here: connect as the owner of the table, not as a superuser, and fill its empty values, "
     "then: ALTER TABLE public.nullable ALTER a SET NOT NULL;"),
    ("BLOCKS", "postgres", "CREATE TABLE public.nullable (", f'column "a" in child table must be marked NOT NULL: {TABLE}'),
    ("ACTION", "postgres", "public.only_sql", f"not in 16, cannot be updated: {DROP_EXTENSION} only_sql;"),
    ("ACTION", "postgres", "public.several()", f"look at this: names pg_start_backup, removed in 15 {NO_PROOF}: after the upgrade call pg_backup_start, which has no exclusive mode"),
    ("ACTION", "postgres", "public.several()", f"look at this: names promote_trigger_file, removed in 16 {NO_PROOF}: call pg_promote"),
    ("ACTION", "-", "effective_io_concurrency = 16", f"{NOT_COPIED}: {SET_AGAIN}"),
    ("ACTION", "-", "old_snapshot_threshold = 1h", f"{NOT_COPIED}: {SET_AGAIN}"),
    ("ACTION", "-", "ssl_ecdh_curve", f"{NOT_COPIED}: {SET_AGAIN}"),
    ("ACTION", "-", "force_parallel_mode = off", f"called debug_parallel_query in 16: {SET_AGAIN}, under its new name"),
    ("ACTION", "-", "vacuum_defer_cleanup_age = 0", f"not in 16: {LEAVE_OUT}"),
}


def check_step_to_16():
    with server(OLD, before=ONLY_HERE, settings=()) as old:
        old.sql(IN_BOTH_STEPS)
        old.configure(CONFIGURED_FOR_16)
        code, shown, errors = old.check(image=MIDDLE)
        found = [tuple(line.split("\t")) for line in shown.splitlines() if "\t" in line]
        assert (code, sorted(found)) == (1, sorted(STEP_TO_16)), \
            f"missing {STEP_TO_16 - set(found)}, too much {set(found) - STEP_TO_16}: {code} {errors}"
        code, shown = old.screen(command=(SCRIPT, MIDDLE), NO_COLOR="1")
        assert code == 1 and shown.startswith("Upgrade check: PostgreSQL 14 \u2192 16\n"), f"{code} {shown}"

        code, shown, errors = old.check(image=OLD)
        assert (code, shown) == (2, "") and "not PostgreSQL 16 or 18" in errors, f"an image of another version: {code} {shown}{errors}"

    with server(OLD, "--data-checksums", settings=()) as old:
        code, shown, errors = old.check(image=MIDDLE)
        row = "ACTION\t-\tdata checksums\ton here, off by default in 16: create the new cluster with initdb --data-checksums"
        assert (code, shown.splitlines()[:-1]) == (0, [row, "0 BLOCKS, 1 ACTION"]), f"initdb of 16 makes no checksums: {code} {shown}{errors}"


# For the shell it would be a command, the end of an index or a pattern.
SHELL_NAME = """a]b"$(id)`id`'@ *\\"""
IN_BACKUP = "CREATE VIEW in_backup AS SELECT pg_is_in_backup();"
MONITOR = "CREATE VIEW monitor AS SELECT buffers_backend FROM pg_stat_bgwriter;"
TO_16 = "stops the step to 16"
ONLY_TO_16 = f"{TO_16}, going straight to 18 avoids it"
ONLY_TO_18 = "stops only the step to 18"
FOR_16, FOR_18 = "only for the step to 16", "only for the step to 18"
UNKNOWN = "step not known"
BOTH_STEPS = {
    ("BLOCKS", "postgres", "CREATE VIEW public.in_backup AS", f"function pg_is_in_backup() does not exist, {TO_16}: {REWRITE}"),
    ("BLOCKS", "postgres", "public.rights.a", f"column type aclitem: its format changed in 16, {TO_16}: change the column to text, or drop it"),
    ("BLOCKS", "postgres", "public.nullable.a", f"NOT NULL in the parent table but not here, {TO_16}: connect as the owner of the table, not as a superuser, and fill its "
     "empty values, then: ALTER TABLE public.nullable ALTER a SET NOT NULL;"),
    ("BLOCKS", "postgres", "CREATE TABLE public.nullable (", f'column "a" in child table "nullable" must be marked NOT NULL; in 16: column "a" in child table must be marked NOT NULL, {TO_16}: {TABLE}'),
    ("BLOCKS", "postgres", "CREATE VIEW public.monitor AS", f'column pg_stat_bgwriter.buffers_backend does not exist, {ONLY_TO_18}: {REWRITE}'),
    ("BLOCKS", "postgres", "pg_catalog.adminpack", f"not in 18: library $libdir/adminpack, {ONLY_TO_18}: {DROP_EXTENSION} adminpack;"),
    ("BLOCKS", SHELL_NAME, "CREATE VIEW public.in_backup AS", f"function pg_is_in_backup() does not exist, {TO_16}: {REWRITE}"),
    ("BLOCKS", SHELL_NAME, "CREATE VIEW public.monitor AS", f"column pg_stat_bgwriter.buffers_backend does not exist, {ONLY_TO_18}: {REWRITE}"),
    ("ACTION", "-", "app", f"md5 password, deprecated in 18, {FOR_18}: set it again with password_encryption = scram-sha-256"),
    ("ACTION", "-", "data checksums", f"off here, on by default in 18, {FOR_18}: pg_checksums --enable on the stopped old server, or initdb --no-data-checksums"),
    ("ACTION", "postgres", "public.only_sql", f"not in 18, cannot be updated: {DROP_EXTENSION} only_sql;"),
    ("ACTION", "postgres", "public.calling", f"calls public.f(integer), which sets no search_path, {FOR_18}: {SET_PATH}: ALTER FUNCTION public.f(integer) SET search_path = ...;"),
    ("ACTION", "postgres", "public.several()", f"look at this: names pg_start_backup, removed in 15 {NO_PROOF}: after the upgrade call pg_backup_start, which has no exclusive mode"),
    ("ACTION", "postgres", "public.several()", f"look at this: names promote_trigger_file, removed in 16 {NO_PROOF}: call pg_promote"),
    ("ACTION", "postgres", "public.several()", f"look at this: names buffers_backend, removed in 17 {NO_PROOF}, {FOR_18}: {READ_IO}"),
    # Only 16 has another default than this.
    ("ACTION", "-", "effective_io_concurrency = 16", f"{NOT_COPIED}, {FOR_16}: {SET_AGAIN}"),
    # What to do differs, and the name of 18 would keep 16 from starting.
    ("ACTION", "-", "old_snapshot_threshold = 1h", f"{NOT_COPIED}, {FOR_16}: {SET_AGAIN}"),
    ("ACTION", "-", "old_snapshot_threshold = 1h", f"not in 18, {FOR_18}: {LEAVE_OUT}"),
    ("ACTION", "-", "ssl_ecdh_curve", f"{NOT_COPIED}, {FOR_16}: {SET_AGAIN}"),
    ("ACTION", "-", "ssl_ecdh_curve", f"called ssl_groups in 18, {FOR_18}: {SET_AGAIN}, under its new name"),
    ("ACTION", "-", "force_parallel_mode = off", f"called debug_parallel_query in 18: {SET_AGAIN}, under its new name"),
    ("ACTION", "-", "vacuum_defer_cleanup_age = 0", f"not in 18: {LEAVE_OUT}"),
}
WAITING = "Checking the step to 16 first, the list comes after it\n"
ON_BOTH_SCREENS = """\
Upgrade check: PostgreSQL 14 \u2192 16 \u2192 18

"""


def rows_of(shown):
    return sorted(tuple(line.split("\t")) for line in shown.splitlines() if "\t" in line)


def check_both_steps():
    with server(OLD, before=ONLY_HERE, settings=()) as old:
        old.sql(IN_BOTH_STEPS)
        old.sql('CREATE DATABASE "{}"'.format(SHELL_NAME.replace('"', '""')))
        old.sql(IN_BACKUP + MONITOR, SHELL_NAME)
        old.configure(CONFIGURED_FOR_16)
        code, shown, errors = old.check(image=None)
        found = set(rows_of(shown))
        assert (code, len(rows_of(shown)), found, errors) == (1, len(BOTH_STEPS), BOTH_STEPS, ""), \
            f"missing {BOTH_STEPS - found}, too much {found - BOTH_STEPS}: {code} {errors}"
        assert shown.splitlines()[-2:] == ["8 BLOCKS, 14 ACTION", "The upgrade must not start. Fix the blockers and run this again."], shown

        # Whatever the script calls its variables: none of them may come from outside.
        names = set(re.findall(r"\b([a-z][a-z0-9_]*)=", SCRIPT.read_text()))
        again = old.check(image=None, through=("env", *(f"{name}=yes" for name in sorted(names))))
        assert again == (code, shown, errors), f"the environment changes the answer: {again}"

        code, screen = old.screen(command=(SCRIPT,), NO_COLOR="1")
        start = ON_BOTH_SCREENS + WAITING + "\x1b[1A\x1b[J"
        assert code == 1 and screen.startswith(start), f"{code} {screen!a}"
        assert """
\u2717 postgres view: public.monitor       column pg_stat_bgwriter.buffers_backend
                                        does not exist, stops only the step to
                                        18
""" in screen and screen.count("\x1b") == 2, f"{screen}"
        code, screen = old.screen(40, command=(SCRIPT,), NO_COLOR="1")
        assert "first, the list\n" in screen and "\x1b[2A\x1b[J" in screen, f"a line that was broken is not taken back: {screen!a}"
        assert not too_wide(re.sub(r"\x1b\[2A\x1b\[J", "", screen), 40), screen


@contextlib.contextmanager
def image_with(base, command="true"):
    """base after the command, under a name that compose.yaml could have."""
    tag = f"psql-cluster:check-upgrade-test-{secrets.token_hex(4)}"
    docker("build", "-q", "-t", tag, "-", input=f"FROM {base}\nRUN {command}\n")
    try:
        yield tag
    finally:
        docker("image", "rm", tag)


def script_with(directory, middle, target):
    """A copy of the script for these two images."""
    scripts = pathlib.Path(directory) / secrets.token_hex(4) / "scripts"
    shutil.copytree(SCRIPT.parent.parent, scripts)
    steps = scripts / "update" / "steps.sh"
    steps.write_text(steps.read_text().replace(f"BINARIES_16={MIDDLE}", f"BINARIES_16={middle}"))
    (scripts.parent / "compose.yaml").write_text(f"    image: {target}\n")
    return scripts / "update" / "check-upgrade.sh"


TURKISH = "localedef -i tr_TR -f UTF-8 tr_TR.UTF-8"
WITHOUT_PGCRYPTO = "rm /usr/lib/postgresql/16/lib/pgcrypto.so /usr/share/postgresql/16/extension/pgcrypto.control"
WITHOUT_HSTORE = "rm /usr/lib/postgresql/16/lib/hstore.so /usr/share/postgresql/16/extension/hstore.control"
WITHOUT_BLOOM = "rm /usr/lib/postgresql/16/lib/bloom.so /usr/share/postgresql/16/extension/bloom.control"


def steps_in(shown, database):
    """What each blocker of the database says about the step."""
    return {(name.split(" WITH ")[0], (re.findall(r".*, (stops [^:]*|step not known): ", text) or [None])[0])
            for level, where, name, text in rows_of(shown) if (level, where) == ("BLOCKS", database)}


def check_one_step_incomplete():
    """A database that only one of the two images can take in."""
    with server(OLD, "--data-checksums", before=ONLY_HERE, settings=()) as old, tempfile.TemporaryDirectory() as temp, \
            image_with(MIDDLE, WITHOUT_PGCRYPTO) as poor_16, image_with(MIDDLE, TURKISH) as turkish_16, \
            image_with(NEW) as plain_18, image_with(NEW, TURKISH) as turkish_18:
        old.sql("CREATE EXTENSION pgcrypto; CREATE DATABASE turkish TEMPLATE template0 LOCALE 'tr_TR.UTF-8'")
        old.sql(IN_BACKUP + MONITOR, "turkish")
        created, in_backup, monitor = "CREATE DATABASE turkish", "CREATE VIEW public.in_backup AS", "CREATE VIEW public.monitor AS"
        for middle, target, lacking, in_postgres, in_turkish in (
                (poor_16, turkish_18, "16", {("public.pgcrypto", ONLY_TO_16)}, {(created, ONLY_TO_16), (in_backup, UNKNOWN), (monitor, UNKNOWN)}),
                (turkish_16, plain_18, "18", set(), {(created, ONLY_TO_18), (in_backup, TO_16)}),
                (MIDDLE, plain_18, "16", set(), {(created, TO_16)})):
            code, shown, errors = old.check(image=None, script=script_with(temp, middle, target))
            found = steps_in(shown, "postgres"), steps_in(shown, "turkish")
            assert found == (in_postgres, in_turkish), f"{lacking} cannot take in turkish: {found} {shown}{errors}"
            assert code == 2 and f"NOT CHECKED: database turkish, step to {lacking}: " in errors, f"{code} {errors}"
            assert errors.endswith(f"1 database(s) could not be checked to the end. {NOT_COMPLETE}\n"), errors


def check_one_step_breaks_off():
    """What the other step has found is shown all the same."""
    in_backup, monitor = "CREATE VIEW public.in_backup AS", "CREATE VIEW public.monitor AS"
    no_initdb, no_files = "rm /usr/lib/postgresql/*/bin/initdb", "rm -r /usr/share/postgresql/*/extension"
    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as plain_18, \
            image_with(MIDDLE, no_initdb) as broken_16, image_with(NEW, no_initdb) as broken_18, image_with(MIDDLE, no_files) as strange_16, \
            image_with(NEW, no_files) as strange_18:
        old.sql(IN_BACKUP + MONITOR)
        for middle, target, expected, reason in (
                (broken_16, plain_18, {(in_backup, UNKNOWN), (monitor, UNKNOWN)}, "empty PostgreSQL 16 does not start"),
                (strange_16, plain_18, {(in_backup, UNKNOWN), (monitor, UNKNOWN)}, "Step to 16: The target image is not one of the Debian based ones"),
                (MIDDLE, broken_18, {(in_backup, TO_16)}, "empty PostgreSQL 18 does not start"),
                (MIDDLE, strange_18, {(in_backup, TO_16)}, "not one of the Debian based ones")):
            code, shown, errors = old.check(image=None, script=script_with(temp, middle, target))
            assert (code, steps_in(shown, "postgres")) == (2, expected) and reason in errors, f"{reason}: {code} {shown}{errors}"
            assert errors.endswith(f"{NOT_COMPLETE}\n"), errors
        code, shown, errors = old.check(image=None, PGPASSWORD="wrong")
        assert (code, shown) == (2, "") and "Step to 16: Cannot connect" in errors, f"a refused login: {code} {shown}{errors}"

        # A command of the script itself fails: 1 would mean that the check has worked.
        for full in ("/16", "/18"):
            failing = pathlib.Path(temp) / "mkdir"
            failing.write_text(f'#!/bin/sh\ncase "$*" in *{full}) echo "No space left on device" >&2; exit 1 ;; esac\nexec {shutil.which("mkdir")} "$@"\n')
            failing.chmod(0o755)
            code, shown, errors = old.check(image=None, PATH=f"{temp}:{os.environ['PATH']}")
            assert code == 2 and "No space left" in errors and errors.endswith(f"{NOT_COMPLETE}\n"), f"broken off at {full}: {code} {shown}{errors}"


# It claims a step that the check does not know: in 16 it fails so late that the time is up.
CLAIMING = f"""
CREATE FUNCTION claim(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $$BEGIN
  IF current_setting('server_version_num')::int / 10000 = 16 THEN PERFORM pg_sleep(100000); END IF;
  IF current_setting('server_version_num')::int / 10000 = 18 THEN RAISE 'x, {ONLY_TO_18}'; END IF;
  RETURN 1;
END$$;
CREATE TABLE parted (a int) PARTITION BY RANGE ((a + public.claim(1)));
"""


def check_claimed_step():
    """Neither a message nor the name "-", which stands for the whole server, makes a step that is not known look known."""
    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as target:
        old.sql('CREATE DATABASE "-"')
        old.sql(CLAIMING + MONITOR, "-")
        code, shown, errors = old.check(image=None, TRIAL_SECONDS="20")
        steps = steps_in(shown, "-")
        assert code == 2 and ("CREATE VIEW public.monitor AS", UNKNOWN) in steps and {step for _, step in steps} == {UNKNOWN}, f"{code} {shown}{errors}"
        assert f"1 database(s) could not be checked to the end. {NOT_COMPLETE}" in errors, errors
        code, shown, errors = old.check(image=None, script=script_with(temp, "postgres:16-not-on-this-machine", target))
        assert code == 1 and {step for _, step in steps_in(shown, "-")} == {UNKNOWN}, f"without the image of 16: {code} {shown}{errors}"


# In 18 the first thing that is wrong with the view is another one.
OTHER_REASON = """
CREATE VIEW mixed AS SELECT buffers_backend, pg_is_in_backup() FROM pg_stat_bgwriter;
"""


def check_other_reason():
    """A reason that only the step to 16 has is not lost behind the one of 18."""
    with server(OLD, "--data-checksums", settings=()) as old:
        old.sql(OTHER_REASON)
        code, shown, errors = old.check(image=None)
        row = ("BLOCKS", "postgres", "CREATE VIEW public.mixed AS",
               f"column pg_stat_bgwriter.buffers_backend does not exist; in 16: function pg_is_in_backup() does not exist, {TO_16}: {REWRITE}")
        assert (code, [found for found in rows_of(shown) if found[0] == "BLOCKS"]) == (1, [row]), f"{code} {shown}{errors}"

    with server(OLD, "--data-checksums") as old, tempfile.TemporaryDirectory() as temp:
        old.sql(PREPARED)
        run = subprocess.Popen([SCRIPT], env=old.env(TMPDIR=temp), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        name = temporary_name(temp)
        wait_until(lambda: second_run(name) or run.poll() is not None, "the step to 18 begins")
        old.sql("ROLLBACK PREPARED 'left behind'")
        shown, errors = run.communicate(timeout=HANG_SECONDS)
        # Committed too late for the test it is in both, and the answer is the same.
        assert steps_in(shown, "postgres") == {("left behind", TO_16)}, f"what has ended is no difference between 16 and 18: {shown}{errors}"


# The view needs the table, which needs the extension. Both constraints begin with the same line, and 16 refuses only the first.
NOT_PROVEN = """
CREATE EXTENSION hstore;
CREATE TABLE docs (h hstore);
CREATE VIEW reading AS SELECT h, pg_is_in_backup() FROM docs;
CREATE TABLE checked (a int);
ALTER TABLE checked ADD CONSTRAINT c1 CHECK (NOT pg_is_in_backup()) NOT VALID;
ALTER TABLE checked ADD CONSTRAINT c2 CHECK (pg_stat_get_buf_written_backend() >= 0) NOT VALID;
"""


def check_step_not_proven():
    """That 16 shows no error of its own for a statement is no proof that it accepts it."""
    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as target, \
            image_with(MIDDLE, WITHOUT_HSTORE) as poor_16:
        old.sql(NOT_PROVEN)
        code, shown, errors = old.check(image=None, script=script_with(temp, poor_16, target))
        steps = steps_in(shown, "postgres")
        view = {step for name, step in steps if name == "CREATE VIEW public.reading AS"}
        assert (code, view) == (1, {UNKNOWN}), f"the view was never tried in 16: {view} {code} {errors}"
        rows = {text.split(": ")[0] for _, _, name, text in rows_of(shown) if name.startswith("ALTER TABLE") and name.endswith("public.checked")}
        assert rows == {f"function pg_is_in_backup() does not exist, {TO_16}", f"function pg_stat_get_buf_written_backend() does not exist, {UNKNOWN}"}, f"{rows}"


# pg_dump writes comments and rights as entries of their own. The access method of bloom has a comment, as those of pgvector.
# The right on a function that 16 does not have is no part of an extension.
COMMENTED = """
CREATE EXTENSION bloom;
COMMENT ON OPERATOR -> (hstore, text) IS 'x';
COMMENT ON TYPE hstore IS 'x';
CREATE ROLE reader;
GRANT USAGE ON TYPE hstore TO reader;
REVOKE ALL ON TYPE hstore FROM public;
GRANT EXECUTE ON FUNCTION hstore_in(cstring) TO reader;
GRANT EXECUTE ON FUNCTION pg_is_in_backup() TO reader;
"""

# Each of them fails in 16 for a reason of its own, and looks like the input function of hstore: with a line of pg_restore in
# the name of the table, in the message of an earlier failure and in a notice.
LIKE_A_MEMBER = r"""
CREATE FUNCTION boom(says text) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $f$
BEGIN
  IF current_setting('server_version_num')::int >= 160000 THEN RAISE NOTICE '%', says; RAISE EXCEPTION '%', says; END IF;
  RETURN 1;
END $f$;
SELECT E'\npg_restore: from TOC entry 1; 1255 ' || 'hstore_in(cstring)'::regprocedure::oid || ' FUNCTION hstore_in(cstring) postgres' AS line \gset
SELECT format('CREATE TABLE %I (a int) PARTITION BY RANGE ((a + public.boom(%L)))', 'a_name' || :'line', 'x'),
  format('CREATE TABLE b_message (a int) PARTITION BY RANGE ((a + public.boom(%L)))', 'x' || :'line'),
  'CREATE TABLE c_after (a int) PARTITION BY RANGE ((a + public.boom($$x$$)))' \gexec
"""


def check_missing_extension():
    """One row for the extension, and one for each object of the user that fails."""
    extension = ("public.hstore", ONLY_TO_16)
    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as target, \
            image_with(MIDDLE, f"{WITHOUT_HSTORE} && {WITHOUT_BLOOM}") as poor_16:
        def found():
            code, shown, errors = old.check(image=None, script=script_with(temp, poor_16, target))
            assert (code, errors) == (1, ""), f"{code} {shown[-300:]}{errors}"
            rows = [row for row in rows_of(shown) if row[0] == "BLOCKS"]
            assert len(rows) == len(steps_in(shown, "postgres")), f"{len(rows)} BLOCKS: {rows[:4]}"
            return steps_in(shown, "postgres")

        old.sql("CREATE EXTENSION hstore")
        assert (rows := found()) == {extension}, f"{len(rows)} BLOCKS for one extension: {sorted(rows)[:4]}"

        old.sql("CREATE TABLE docs (id int PRIMARY KEY, h hstore); CREATE INDEX ON docs USING gin (h);" + IN_BACKUP)
        rows = found()
        assert rows == {extension, ("CREATE TABLE public.docs (", ONLY_TO_16), ("CREATE VIEW public.in_backup AS", TO_16)}, f"{rows}"

        old.sql("DROP TABLE docs; DROP VIEW in_backup")
        old.sql(COMMENTED)
        rows = found()
        right = ("GRANT ALL ON FUNCTION pg_catalog.pg_is_in_backup() TO reader;", TO_16)
        assert rows == {extension, ("public.bloom", ONLY_TO_16), right}, f"comments and rights: {rows}"
        old.sql("DROP EXTENSION bloom; REVOKE ALL ON FUNCTION pg_is_in_backup() FROM reader")

        old.sql(LIKE_A_MEMBER)
        code, shown, errors = old.check(image=poor_16)
        names = [row[2] for row in rows_of(shown) if row[0] == "BLOCKS"]
        assert (code, names) == (1, ["CREATE TABLE public.\"a_name", "CREATE TABLE public.b_message (", "CREATE TABLE public.c_after (", "public.hstore"]), \
            f"a failure is taken for one of the extension: {code} {names} {errors}"


# postgres has a blocker for both steps and one for 18 alone, docs one for 16 alone, sales one for 18 alone.
TO_SUM_UP = """
CREATE DATABASE closed ALLOW_CONNECTIONS false;
CREATE DATABASE crm;
CREATE DATABASE docs;
CREATE DATABASE sales;
"""
SUMMARY = """
             16            18
\u2717 closed     1 blocker     1 blocker
\u2713 crm        ready         ready
\u2717 docs       1 blocker     ready
\u2717 postgres   1 blocker     2 blockers
\u2717 sales      ready         1 blocker
\u2713 template1  ready         ready

5 BLOCKS (\u2717), 1 ACTION (!)
The upgrade must not start. Fix the blockers of closed, docs, postgres and 1
             more, and run this again.
"""
SUMMARY_18 = """
             18
\u2717 server     1 blocker
\u2717 closed     1 blocker
\u2713 crm        ready
\u2713 docs       ready
\u2717 postgres   2 blockers
\u2717 sales      1 blocker
\u2713 template1  ready
\u2717 template0  1 blocker

6 BLOCKS (\u2717), 0 ACTION (!)
The upgrade must not start. Fix the blockers of server, closed, postgres and 2
             more, and run this again.
"""
# crm refuses the connection. Two names do not fit into their column, and one of them is made to look like a line of its own.
FORGED_LINE = "sales      ready         ready"
LONG_NAME = "x" * 37 + " \u2713 crm   ready  ready"
SUMMARY_40 = """
             16            18
? crm        not checked   not checked
\u2713 postgres   ready         ready
\u2713 template1  ready         ready
\u2713 "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
             \u2713 crm   ready  ready"
             ready         ready
\u2713 \u8cc7\u6599\u5eab\u8cc7\u6599\u5eab
             ready         ready

0 BLOCKS (\u2717), 1 ACTION (!)
"""
WITHOUT_16 = """
             16            18
? postgres   not checked   ready
? template1  not checked   ready

0 BLOCKS (\u2717), 0 ACTION (!)
The step to 16 was not checked: its image is not on this machine. Get it and run
             this again:
docker pull postgres:16-not-on-this-machine
Nothing that was found stops the step to 18, and no work is left.
"""


def check_summary():
    """One line per database at the end of the list on a terminal."""
    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as target, \
            image_with(MIDDLE, WITHOUT_HSTORE) as poor_16:
        old.sql(TO_SUM_UP)
        old.sql(IN_BACKUP + MONITOR)
        old.sql("CREATE EXTENSION hstore", "docs")
        old.sql(MONITOR, "sales")
        code, screen = old.screen(command=(script_with(temp, poor_16, target),), NO_COLOR="1")
        assert code == 1 and screen.endswith(SUMMARY), f"{code} {screen}"

        old.sql("CREATE ROLE tuned; ALTER ROLE tuned SET force_parallel_mode = on; ALTER DATABASE template0 ALLOW_CONNECTIONS true")
        code, screen = old.screen(NO_COLOR="1")
        assert code == 1 and screen.endswith(SUMMARY_18), f"one image: {code} {screen}"

    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as target:
        code, screen = old.screen(command=(script_with(temp, "postgres:16-not-on-this-machine", target),), NO_COLOR="1")
        assert code == 0 and screen.endswith(WITHOUT_16), f"without the image of 16: {code} {screen}"

        old.sql(f'CREATE DATABASE "{LONG_NAME}"')
        old.sql('CREATE DATABASE "\u8cc7\u6599\u5eab\u8cc7\u6599\u5eab"')
        old.sql("CREATE DATABASE crm")
        docker("exec", old.name, "sed", "-i", "1i host crm all all reject", "/var/lib/postgresql/data/pg_hba.conf")
        old.sql("SELECT pg_reload_conf()")
        old.sql(f'CREATE DATABASE server; CREATE DATABASE "{FORGED_LINE}"')
        _, screen = old.screen(NO_COLOR="1")
        assert f'\n\u2713 "{FORGED_LINE}"\n             ready\n\u2713 "server"   ready\n' in screen, f"a name looks like another line: {screen}"
        old.sql(f'DROP DATABASE server; DROP DATABASE "{FORGED_LINE}"')
        code, screen = old.screen(40, command=(SCRIPT,), stderr=subprocess.DEVNULL, NO_COLOR="1")
        assert code == 2 and screen.endswith(SUMMARY_40), f"40 columns: {code} {screen}"
        code, screen = old.screen(20, command=(SCRIPT,), stderr=subprocess.DEVNULL, NO_COLOR="1")
        lines = screen.split("\x1b[J")[-1]
        assert code == 2 and not too_wide(lines, 20) and "\n             16\n             18\n? crm" in lines, f"20 columns: {code} {screen}"


def check_closed_outputs():
    with server(OLD, "--data-checksums") as old, tempfile.TemporaryDirectory() as temp:
        # A background job may not write to such a terminal.
        code, screen = old.screen(command=("setsid", "-cw", "bash", "-c", 'stty tostop; exec "$0"', SCRIPT))
        assert code == 0 and "Nothing that was found" in screen, f"stty tostop: {code} {screen}"

        # "2>&1 | tee report": a Ctrl-C ends tee too, and there is a message of the step to 16 that nobody reads.
        old.sql("CREATE DATABASE a_refused")
        old.sql("CREATE DATABASE busy")
        docker("exec", old.name, "sed", "-i", "1i host a_refused all all reject", "/var/lib/postgresql/data/pg_hba.conf")
        old.sql("SELECT pg_reload_conf()")
        lock = subprocess.Popen(["docker", "exec", old.name, "psql", "-qU", "postgres", "busy", "-c", "BEGIN", "-c", "LOCK pg_inherits",
                                 "-c", r"\warn locked", "-c", "SELECT pg_sleep(100000)"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert lock.stderr.readline() == b"locked\n"
        run = subprocess.Popen([SCRIPT], env=old.env(TMPDIR=temp), stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        docker("exec", old.name, "bash", "-c", FREEZE)
        run.stdout.close()
        run.stderr.close()
        os.killpg(run.pid, signal.SIGINT)
        run.wait(timeout=HANG_SECONDS)
        left = list(pathlib.Path(temp).iterdir())
        lock.kill()
        lock.wait()
        assert not left, f"a closed output leaves files behind: {left}"


def check_without_image_of_16():
    """Nothing is downloaded, and nobody is told that the step to 16 is fine."""
    missing = "postgres:16-not-on-this-machine"
    with server(OLD, "--data-checksums", settings=()) as old, tempfile.TemporaryDirectory() as temp, image_with(NEW) as target:
        old.sql(IN_BACKUP)
        script = script_with(temp, missing, target)
        code, shown, errors = old.check(image=None, script=script)
        assert (code, steps_in(shown, "postgres"), errors) == (1, {("CREATE VIEW public.in_backup AS", UNKNOWN)}, ""), f"{code} {shown}{errors}"
        assert shown.splitlines()[1:] == [
            "1 BLOCKS, 0 ACTION", "The step to 16 was not checked: its image is not on this machine. Get it and run this again:",
            f"docker pull {missing}", "The upgrade must not start. Fix the blockers and run this again."], shown
        code, screen = old.screen(command=(script,), NO_COLOR="1")
        assert code == 1 and screen.startswith("Upgrade check: PostgreSQL 14 \u2192 18\n\n\u2717") and f"\ndocker pull {missing}\n" in screen, screen

        code, shown, errors = old.check(image=None, script=script_with(temp, MIDDLE, "psql-cluster:not-built"))
        assert (code, shown) == (2, "") and "psql-cluster:not-built is not on this machine" in errors, f"{code} {shown}{errors}"


def check_other_version():
    with server(NEW) as new:
        code, shown, errors = new.check()
        assert code == 2 and "14" in errors, f"the rules are for 14 only: {code} {shown}{errors}"


if __name__ == "__main__":
    # A job in the background of a script ignores SIGINT, and so would everything it starts.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    # All of them, or the ones that are named: test_check_upgrade.py check_clean
    checks = [value for name, value in list(globals().items()) if name.startswith("check_")
              and (len(sys.argv) == 1 or name in sys.argv[1:])]
    # By far the longest ones: started last, everything would wait for them.
    checks.sort(key=lambda check: check not in (check_rehearsal, check_samples))
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        running = [pool.submit(check) for check in checks]
    failures = [f"{check.__name__}: {done.exception()}" for check, done in zip(checks, running) if done.exception()]
    print("\n\n".join(failures) or "ok")
    sys.exit(bool(failures or not checks))
