"""Only an explicit new installation may initialize an empty schema."""

import argparse
from app.desktop.roles import migrate

parser = argparse.ArgumentParser()
action = parser.add_mutually_exclusive_group()
action.add_argument("--verify", action="store_true")
action.add_argument("--initialize-empty", action="store_true")
migrate(initialize_empty=parser.parse_args().initialize_empty)
print("Active database verified")
