import os, io, json, re, math, asyncio, requests
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError
from PIL import Image
import aiohttp

load_dotenv()
PUBLIC_KEY = os.getenv("DISCORD_PUBLIC_KEY")
HELIUS_API_KEY = os.getenv("HELIUS_API_KEY")
UPDATE_AUTHORITY = os.getenv("UPDATE_AUTHORITY")

app = FastAPI()

NAME_PATTERN = re.compile(r"^Mindfolk\\s+Founder\\s+#(\\d+)$", re.IGNORECASE)
HELIUS_BASE = "https://api.helius.xyz"
NFT_CACHE = {}

def safe_get(d, path, default=None):
    cur = d
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur

def get_image_from_uri(uri: str):
    if not uri: return None
    try:
        meta = requests.get(uri, timeout=30).json()
        return meta.get("image")
    except Exception:
        return None

def download_image(url: str, timeout=30):
    try:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content)).convert("RGBA")
    except Exception:
        return None

def build_collage(image_urls, grid, tile, center_scale=2.0) -> bytes:
    total = grid * grid
    if not image_urls: image_urls = [None]
    src = (image_urls * math.ceil(total / len(image_urls)))[:total]

    W, H = grid*tile, grid*tile
    canvas = Image.new("RGBA", (W, H), (255,255,255,255))

    tiles = []
    for u in src:
        im = download_image(u) if u else None
        if im is None:
            im = Image.new("RGBA", (tile, tile), (230,230,230,255))
        tiles.append(im.resize((tile, tile), Image.LANCZOS))

    i = 0
    for r in range(grid):
        for c in range(grid):
            canvas.alpha_composite(tiles[i], (c*tile, r*tile)); i += 1

    center_idx = (grid//2)*grid + (grid//2)
    center_url = src[center_idx]
    cim = download_image(center_url) if center_url else None
    if cim is None:
        cim = Image.new("RGBA", (tile, tile), (200,200,200,255))
    big = int(tile*center_scale)
    cim = cim.resize((big, big), Image.LANCZOS)
    left = (grid//2)*tile + int((tile - big)/2)
    top  = (grid//2)*tile + int((tile - big)/2)
    canvas.alpha_composite(cim, (left, top))

    out = io.BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    out.seek(0)
    return out.read()

def parse_numbers(arg_str: str):
    tokens = re.split(r"[,\s]+", arg_str.strip())
    nums = []
    for t in tokens:
        if t.isdigit():
            nums.append(int(t))
    return nums

def find_images_by_numbers(numbers):
    return [NFT_CACHE.get(n, {}).get("image") for n in numbers]

def load_cache():
    global NFT_CACHE
    NFT_CACHE.clear()
    page = 1
    while True:
        url = f"{HELIUS_BASE}/v0/addresses/{UPDATE_AUTHORITY}/nfts"
        params = {"api-key": HELIUS_API_KEY, "page": page, "limit": 1000}
        resp = requests.get(url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if not data: break
        for item in data:
            name = item.get("name") or safe_get(item, ["onChainMetadata","metadata","data","name"])
            if not name: continue
            m = NAME_PATTERN.match(name.strip())
            if not m: continue
            number = int(m.group(1))
            uri = safe_get(item, ["offChainData","metadataUri"]) or safe_get(item, ["onChainMetadata","metadata","data","uri"])
            img = get_image_from_uri(uri) if uri else None
            NFT_CACHE[number] = {"name": name, "image": img}
        if len(data) < 1000: break
        page += 1

load_cache()

def verify_signature(req: Request, body: bytes):
    sig = req.headers.get("X-Signature-Ed25519")
    ts = req.headers.get("X-Signature-Timestamp")
    if not sig or not ts:
        raise HTTPException(status_code=401, detail="Missing signature headers")
    try:
        vk = VerifyKey(bytes.fromhex(PUBLIC_KEY))
        vk.verify(ts.encode() + body, bytes.fromhex(sig))
    except BadSignatureError:
        raise HTTPException(status_code=401, detail="Invalid request signature")

@app.post("/interactions")
async def interactions(req: Request):
    raw = await req.body()
    verify_signature(req, raw)
    payload = json.loads(raw.decode("utf-8"))
    t = payload.get("type")

    if t == 1:  # PING
        return JSONResponse({"type": 1})

    if t == 2:  # APPLICATION_COMMAND
        data = payload.get("data", {})
        name = data.get("name", "")
        options = data.get("options", []) or []
        numbers_arg = ""
        for opt in options:
            if opt.get("name") == "numbers":
                numbers_arg = opt.get("value", "")
                break

        token = payload.get("token")
        app_id = payload.get("application_id")

        ack = {"type": 5, "data": {"content": "Building your collage…"}}
        asyncio.create_task(process_and_edit_followup(name, numbers_arg, app_id, token))
        return JSONResponse(ack)

    return JSONResponse({"type": 4, "data": {"content": "Unsupported"}}, status_code=200)

async def process_and_edit_followup(command_name, numbers_arg, app_id, token):
    try:
        nums = parse_numbers(numbers_arg)
        if not nums:
            await edit_original(app_id, token, "Please provide numbers, e.g. `/collage3 numbers: 101,202,303,...`")
            return

        grid, tile, scale = (3, 400, 2.0) if command_name == "collage3" else (9, 140, 2.0)
        urls = find_images_by_numbers(nums)
        img = build_collage(urls, grid=grid, tile=tile, center_scale=scale)
        await edit_original(app_id, token, "Here’s your collage:", img, "collage.png")
    except Exception as e:
        await edit_original(app_id, token, f"Error: {e}", None, None)

async def edit_original(app_id, token, content, file_bytes=None, filename="file.png"):
    url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}/messages/@original"
    if file_bytes:
        import aiohttp
        form = aiohttp.FormData()
        form.add_field("payload_json", json.dumps({"content": content}))
        form.add_field("files[0]", file_bytes, filename=filename, content_type="image/png")
        async with aiohttp.ClientSession() as s:
            async with s.patch(url, data=form) as r:
                await r.read()
    else:
        requests.patch(url, json={"content": content}, timeout=30)
