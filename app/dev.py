import sys

import uvicorn


def main() -> None:
    uvicorn.main(args=["app.main:app", "--reload", *sys.argv[1:]], prog_name="dev")
