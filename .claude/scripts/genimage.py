"""Generate an image with OpenAI's image model, reading the key from the repo's git-ignored .env.

usage:
  python .claude/scripts/genimage.py --prompt-file prompt.txt --out picture.png [--size 1024x1536] [--quality high]
  python .claude/scripts/genimage.py --prompt "..." --out picture.png

.env keys: OPENAI_API_KEY (required), OPENAI_IMAGE_MODEL (default gpt-image-1).
The key is never printed. An image model draws an illustration, not a measured drawing: check every label and
dimension against the source before publishing it, and prefer a plotted drawing where exact geometry matters.
"""
import argparse, base64, os, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load_env(path=ROOT / ".env"):
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--prompt"); g.add_argument("--prompt-file")
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", default="1024x1536", help="1024x1024, 1024x1536 (portrait) or 1536x1024")
    ap.add_argument("--quality", default="high", help="low / medium / high")
    a = ap.parse_args()
    env = load_env()
    key = env.get("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not key:
        sys.exit(f"OPENAI_API_KEY is empty: paste it into {ROOT / '.env'} (git-ignored)")
    model = env.get("OPENAI_IMAGE_MODEL") or "gpt-image-1"
    prompt = a.prompt or pathlib.Path(a.prompt_file).read_text(encoding="utf-8")
    from openai import OpenAI
    client = OpenAI(api_key=key)
    r = client.images.generate(model=model, prompt=prompt, size=a.size, quality=a.quality, n=1)
    data = base64.b64decode(r.data[0].b64_json)
    out = pathlib.Path(a.out); out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(data)
    print(f"wrote {out} ({len(data)} bytes) with {model}")


if __name__ == "__main__":
    main()
