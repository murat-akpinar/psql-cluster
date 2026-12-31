"""A sample application that survives a failover and writes every order exactly once (docs/OPERASYON.md).

python3 sample_client.py SECONDS CONNECTION_STRING; the password comes from PGPASSWORD. The owner of the tables made:
CREATE TABLE orders (request_id uuid PRIMARY KEY, item text NOT NULL)
"""
import random
import sys
import time
import uuid

import psycopg2
from psycopg2 import errors

# Longer than a failover; after it the caller hears of the failure.
GIVE_UP_AFTER = 120
MAX_PAUSE = 5
# When the machine on the other side loses power nothing tells the client; this finds it in about 25 seconds.
# A COMMIT that waits for a replica has no limit: whoever cancels it no longer knows that the order survives a failover.
NETWORK = {"connect_timeout": 5, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3, "tcp_user_timeout": 25000}
# The last one: for a moment the old primary may still answer, but only for reading.
RETRY = (psycopg2.OperationalError, psycopg2.InterfaceError, errors.ReadOnlySqlTransaction)


class Orders:
    def __init__(self, target):
        self.target = target
        self.connection = None

    def add(self, request_id, item):
        """True when this call wrote the order, False when an earlier one had. The same id may be sent any number of times."""
        if self.connection is None:
            self.connection = psycopg2.connect(self.target, **NETWORK)
        with self.connection.cursor() as cursor:
            # Not DO NOTHING: a COMMIT that wrote nothing does not wait for the replica, and the first try may be on the
            # primary only. xmax is 0 in a new row.
            cursor.execute("""INSERT INTO orders VALUES (%s, %s)
                ON CONFLICT (request_id) DO UPDATE SET request_id = excluded.request_id RETURNING xmax = 0""", (request_id, item))
            is_new = cursor.fetchone()[0]
        self.connection.commit()
        return is_new

    def drop_connection(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None


def add_order(orders, request_id, item):
    """Tries until the order is known to be written. Returns (errors on the way, was it there already)."""
    failures = 0
    until = time.monotonic() + GIVE_UP_AFTER
    while True:
        try:
            return failures, not orders.add(request_id, item)
        except psycopg2.Error as error:
            # If COMMIT got no reply, the order may be written or not. The same request_id makes the retry safe.
            orders.drop_connection()
            if not isinstance(error, RETRY) or time.monotonic() > until:
                raise
            failures += 1
            print(f"retry {failures}: {str(error).strip().splitlines()[0]}", file=sys.stderr)
            time.sleep(random.uniform(0, min(MAX_PAUSE, 0.2 * 2 ** failures)))


def main(seconds, target):
    orders = Orders(target)
    written = retried = already_there = 0
    longest = 0.0
    until = time.monotonic() + float(seconds)
    while time.monotonic() < until:
        started = time.monotonic()
        # Made once per order, before the first try. In a real application it comes with the user's request.
        failures, was_there = add_order(orders, str(uuid.uuid4()), "book")
        longest = max(longest, time.monotonic() - started)
        written += 1
        retried += failures > 0
        already_there += was_there
    orders.drop_connection()
    print(f"written={written} retried={retried} already_there={already_there} longest_wait={longest:.1f}s")


if __name__ == "__main__":
    main(*sys.argv[1:])
