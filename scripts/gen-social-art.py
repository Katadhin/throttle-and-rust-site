#!/usr/bin/env python3
"""Render social art for a showrunner post, in the exact sizes the posts need.

The showrunner brief used to carry only an IMAGE PROMPT, so every post that
needed art waited on a person to run Gemini by hand. This renders it the same
way gen-ghost-track.py renders the Canary ghost-track art (Gemini / Imagen API,
key in scripts/.gemini_key or GEMINI_API_KEY), then cover-crops each size from
the closest native aspect so nothing is stretched.

Runs on John's Mac (open network). The cloud session can't reach Google's API.

    # the showrunner's call: square for Facebook/Instagram/X, plus a YouTube thumb
    python3 scripts/gen-social-art.py vanishing-roadside \
        --prompt "A forgotten two-lane highway at golden hour ..." \
        --sizes 1080x1080,1280x720

    # a post that links to a page also wants the 1200x630 link card
    python3 scripts/gen-social-art.py golden-gate-register --prompt "..." \
        --sizes 1080x1080,1200x630

    # a photoreal imagining of a REAL, named place keeps the pixel label
    python3 scripts/gen-social-art.py hamburg-speedway --prompt "..." \
        --label "Hamburg Speedway"

    # test the crop path with no API call
    python3 scripts/gen-social-art.py test --source images/hero-property.jpg

Output goes to "~/Claude/Projects/Throttle & Rust — Post Deployment/social-art/"
as YYYY-MM-DD-<slug>-<W>x<H>.jpg, and the last line printed is a JSON manifest
({"files": [...], "prompt": ..., "model": ...}) the showrunner reads to attach
the files. Nothing here posts, commits, pushes or emails.
"""

import argparse
import base64
import datetime
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LABELER = os.path.join(ROOT, "scripts", "label-imagined.py")
DEFAULT_OUT = os.path.expanduser(
    "~/Claude/Projects/Throttle & Rust — Post Deployment/social-art")

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_IMAGEN_MODEL = "imagen-3.0-generate-002"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash-image"

# Imagen's native aspect ratios. Each requested size renders from the closest.
NATIVE = {"1:1": 1.0, "4:3": 4 / 3, "3:4": 3 / 4, "16:9": 16 / 9, "9:16": 9 / 16}

# House guardrails for showrunner art. The brief's prompt already carries the
# look (Portra, 35mm, golden hour, rust/cream/charcoal/dust); this adds only the
# anti-slop rules every generation needs.
HOUSE_GUARD = (" No readable text, no signage you can read, no logos, no legible "
               "numbers, no close-up hands or faces.")


def get_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    keyfile = os.path.join(ROOT, "scripts", ".gemini_key")
    if os.path.isfile(keyfile):
        return open(keyfile).read().strip()
    sys.exit("NO_KEY: set GEMINI_API_KEY or write scripts/.gemini_key.")


def _post(url, payload):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit("API_ERROR %s: %s" % (e.code, e.read().decode(errors="replace")[:800]))
    except urllib.error.URLError as e:
        sys.exit("NO_NETWORK: %s (run this on the Mac, not the cloud)" % e.reason)


def gen_imagen(prompt, key, model, aspect):
    out = _post("%s/models/%s:predict?key=%s" % (API_BASE, model, key),
                {"instances": [{"prompt": prompt}],
                 "parameters": {"sampleCount": 1, "aspectRatio": aspect}})
    preds = out.get("predictions") or []
    if not preds or "bytesBase64Encoded" not in preds[0]:
        sys.exit("NO_IMAGE: %s" % json.dumps(out)[:600])
    return base64.b64decode(preds[0]["bytesBase64Encoded"])


def gen_gemini(prompt, key, model, aspect):
    out = _post("%s/models/%s:generateContent?key=%s" % (API_BASE, model, key),
                {"contents": [{"parts": [{"text": prompt + " Aspect ratio %s." % aspect}]}],
                 "generationConfig": {"responseModalities": ["IMAGE"],
                                      "imageConfig": {"aspectRatio": aspect}}})
    for cand in out.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"])
    sys.exit("NO_IMAGE: %s" % json.dumps(out)[:600])


def parse_sizes(text):
    sizes = []
    for chunk in text.split(","):
        w, h = chunk.lower().strip().split("x")
        sizes.append((int(w), int(h)))
    return sizes


def nearest_aspect(w, h):
    r = w / h
    return min(NATIVE, key=lambda k: abs(NATIVE[k] - r))


def cover(im, w, h):
    """Scale to cover w x h, then centre-crop. Never stretches."""
    scale = max(w / im.width, h / im.height)
    rw, rh = int(im.width * scale + 0.5), int(im.height * scale + 0.5)
    im = im.resize((rw, rh), Image.LANCZOS)
    left, top = (rw - w) // 2, (rh - h) // 2
    return im.crop((left, top, left + w, top + h))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("slug", help="short name for the post, e.g. vanishing-roadside")
    ap.add_argument("--prompt", help="the brief's IMAGE PROMPT, verbatim")
    ap.add_argument("--sizes", default="1080x1080",
                    help="comma list, e.g. 1080x1080,1200x630,1280x720")
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--label", help="real place name: burns the imagined bar into the pixels")
    ap.add_argument("--engine", choices=["imagen", "gemini"], default="imagen")
    ap.add_argument("--model")
    ap.add_argument("--source", help="crop an existing image instead of calling the API (testing)")
    args = ap.parse_args()

    sizes = parse_sizes(args.sizes)
    os.makedirs(args.out_dir, exist_ok=True)
    today = datetime.date.today().isoformat()
    model = args.model or (DEFAULT_GEMINI_MODEL if args.engine == "gemini"
                           else DEFAULT_IMAGEN_MODEL)

    if not args.source and not args.prompt:
        ap.error("--prompt is required unless --source is given")
    prompt = (args.prompt or "").strip()
    if prompt and "no readable" not in prompt.lower():
        prompt += HOUSE_GUARD

    # One render per native aspect, reused for every size that maps to it.
    renders = {}
    key = None if args.source else get_key()
    for w, h in sizes:
        aspect = nearest_aspect(w, h)
        if aspect in renders:
            continue
        if args.source:
            renders[aspect] = Image.open(args.source).convert("RGB")
            continue
        raw = (gen_imagen if args.engine == "imagen" else gen_gemini)(
            prompt, key, model, aspect)
        src = os.path.join(args.out_dir, "%s-%s-source-%s.png"
                           % (today, args.slug, aspect.replace(":", "x")))
        open(src, "wb").write(raw)
        renders[aspect] = Image.open(io.BytesIO(raw)).convert("RGB")

    files = []
    for w, h in sizes:
        im = cover(renders[nearest_aspect(w, h)], w, h)
        out = os.path.join(args.out_dir, "%s-%s-%dx%d.jpg" % (today, args.slug, w, h))
        if args.label:
            # label-imagined.py appends a two-line bar below the photo. Size the
            # photo so photo + bar lands exactly on h, so the bar is never cropped.
            def bar_for(ph):
                return int(max(34, int(ph * 0.075)) * 1.75)
            ph = h
            while ph + bar_for(ph) > h:
                ph -= 1
            im = cover(renders[nearest_aspect(w, h)], w, ph)
            tmp = out + ".unlabelled.jpg"
            im.save(tmp, "JPEG", quality=95)
            subprocess.run([sys.executable, LABELER, tmp, out, "--name", args.label],
                           check=True, stdout=subprocess.DEVNULL)
            os.remove(tmp)
            im = Image.open(out).convert("RGB")
            if im.size != (w, h):  # off by a pixel or two: pad the bar, keep it whole
                canvas = Image.new("RGB", (w, h), (28, 31, 38))
                canvas.paste(im, (0, 0))
                im = canvas
        im.save(out, "JPEG", quality=92, optimize=True, progressive=True)
        files.append(out)
        print("wrote %s" % out)

    print(json.dumps({"files": files, "prompt": prompt,
                      "model": "source-file" if args.source else model}))


if __name__ == "__main__":
    main()
