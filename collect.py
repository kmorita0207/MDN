"""起動用スクリプト:  py collect.py [devices.csv] [オプション]"""

import sys

from config_collector.cli import main

if __name__ == "__main__":
    sys.exit(main())
