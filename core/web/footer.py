"""The deployed commit in the page footer."""

import os
import re
import subprocess
from functools import lru_cache


@lru_cache(maxsize=1)
def deployed_commit():
    """Deployed SHA from ``GIT_COMMIT`` (set by scripts/start-web.sh) or git HEAD, else None."""
    sha = os.environ.get("GIT_COMMIT", "").strip()
    if not sha:
        try:
            sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                capture_output=True,
                check=True,
                text=True,
                timeout=1,
            ).stdout.strip()
        except OSError, subprocess.SubprocessError:
            return None
    sha = sha.lower()
    return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None


def deployment_metadata(_request):
    """Context processor: the commit the footer links to."""
    sha = deployed_commit()
    return {"deployed_commit_short": sha[:7], "deployed_commit_full": sha} if sha else {}
