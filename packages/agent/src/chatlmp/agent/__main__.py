"""`python -m chatlmp.agent …`: the CLI, for an install of chatlmp-agent without the `chatlmp` distribution, which
is the one that declares the `chatlmp` command (packages/agent/README.md)."""
import sys

from .cli import main

sys.exit(main())
