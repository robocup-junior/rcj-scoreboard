"""Keep ``seed_demo`` pointed at the soccer demo, as documented in the README.

The onboarding sample is available as ``seed_onboarding_demo``.
"""

from soccer.management.commands.seed_demo import Command

__all__ = ["Command"]
