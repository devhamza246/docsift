"""Create the bucket of a throwaway storage; on a busy machine its name or port can need a while. Costs nothing."""

import sys
import time

from botocore.exceptions import BotoCoreError, ClientError

from app import storage

TRIES, PAUSE_S = 45, 2


def main() -> int:
    for _ in range(TRIES):
        try:
            storage.ensure_bucket()
            return 0
        except (BotoCoreError, ClientError) as exc:
            error = exc
            time.sleep(PAUSE_S)
    print(f"the storage did not answer: {type(error).__name__}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
