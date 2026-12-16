"""Opt-in profile. Run python -m examples.gpt_gateway [api|worker|verify]."""
import argparse
import asyncio
import getpass
import os


def configure():
    key = os.environ.get("WORKBUDDY_GPT_KEY") or getpass.getpass("GPT gateway key: ")
    if not key.strip():
        raise SystemExit("Missing gateway credential")
    os.environ.update(LLM_API_KEY=key.strip(), LLM_BASE_URL="https://hk2.e6t.cn/v1",
                      LLM_MODEL=os.getenv("WORKBUDDY_GPT_MODEL", "gpt-6.2-astra"), LLM_STREAM="1")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["api", "worker", "verify"], default="api", nargs="?")
    args = parser.parse_args()
    configure()
    if args.mode == "worker":
        from agent.runtime.worker import standalone
        asyncio.run(standalone())
    elif args.mode == "verify":
        from examples.verify_gpt import run
        run()
    else:
        import uvicorn
        uvicorn.run("agent.api.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
