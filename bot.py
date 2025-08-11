# bot.py — Mindfolk bot with LANDSCAPE collage, centered last row,
# starry banner (no overlap), and starry collage background.
# Commands:
#   !nft <number or '#123'>
#   !collage <1–9 numbers>
#   !rebuild   (admin only)
#   !ping
#
# Requirements:
#   python3 -m pip install -U discord.py python-dotenv requests pillow
#
# .env (same folder):
#   DISCORD_TOKEN=your_discord_bot_token
#   HELIUS_API_KEY=your_helius_api_key
#   UPDATE_AUTHORITY=FoLKcxYogtAJxFupj63oEpovopznRPiRWBjkyfwSkVVr

import os, io, re, time, errno, asyncio, math, random, requests
from typing import List, Tuple
from dotenv import load_dotenv
import discord
from discord.ext import commands
from PIL import Image, ImageOps, ImageDraw, ImageFont, ImageFilter

# ---------------- Env ----------------
load_dotenv()
DISCORD_TOKEN    = os.getenv("DISCORD_TOKEN")
HELIUS_API_KEY   = os.getenv("HELIUS_API_KEY")
UPDATE_AUTHORITY = os.getenv("UPDATE_AUTHORITY")

if not (DISCORD_TOKEN and HELIUS_API_KEY and UPDATE_AUTHORITY):
    raise SystemExit("Missing DISCORD_TOKEN / HELIUS_API_KEY / UPDATE_AUTHORITY in .env")

# ---------------- Discord ----------------
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

# ---------------- Helius DAS ----------------
HELIUS_DAS_URL = f"https://mainnet.helius-rpc.com/?api-key={HELIUS_API_KEY}"

# ---------------- HTTP session ----------------
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "MindfolkBot/1.8 (+discord)"})

# ---------------- Gateways ----------------
IPFS_GATEWAYS = [
    "https://cloudflare-ipfs.com/ipfs/",
    "https://ipfs.io/ipfs/",
    "https://gateway.pinata.cloud/ipfs/",
]
ARWEAVE_GATEWAYS = [
    "https://arweave.net/",
    "https://ar-io.net/",
]

def normalize_ipfs(u: str) -> List[str]:
    path = u[len("ipfs://"):]
    if path.startswith("ipfs/"):
        path = path[5:]
    path = path.lstrip("/")
    return [g + path for g in IPFS_GATEWAYS]

def normalize_ar(u: str) -> List[str]:
    path = u[len("ar://"):].lstrip("/")
    return [g + path for g in ARWEAVE_GATEWAYS]

def normalize_candidates(u: str | None) -> List[str]:
    if not u:
        return []
    u = u.strip()
    if u.startswith("ipfs://"):
        return normalize_ipfs(u)
    if u.startswith("ar://"):
        return normalize_ar(u)
    return [u]

def http_get_first_ok(urls: List[str], timeout=10, retries_per_url=1) -> requests.Response | None:
    for url in urls:
        for _ in range(retries_per_url):
            try:
                r = SESSION.get(url, timeout=timeout)
                r.raise_for_status()
                return r
            except Exception:
                time.sleep(0.2)
    return None

# ----- extract image candidates from DAS asset -----
def extract_image_candidates_from_asset(asset: dict) -> List[str]:
    content = asset.get("content") or {}
    links   = content.get("links") or {}
    files   = content.get("files") or []

    if isinstance(links, dict) and links.get("image"):
        cands = normalize_candidates(links.get("image"))
        if cands: return cands

    if isinstance(files, list) and files:
        uri = (files[0] or {}).get("uri")
        cands = normalize_candidates(uri)
        if cands: return cands

    json_uri = content.get("json_uri")
    for cand in normalize_candidates(json_uri):
        try:
            r = SESSION.get(cand, timeout=10)
            r.raise_for_status()
            meta = r.json()
            img_cands = normalize_candidates(meta.get("image"))
            if img_cands:
                return img_cands
        except Exception:
            continue
    return []

# ---------------- Cache (number -> candidate_urls) ----------------
NFT_CACHE: dict[int, List[str]] = {}

async def build_cache():
    NFT_CACHE.clear()
    page, cached = 1, 0
    print("[CACHE] Building Mindfolk cache via Helius DAS…")
    tail_num = re.compile(r'#\s*0*(\d+)\s*$', re.IGNORECASE)

    while True:
        payload = {
            "jsonrpc": "2.0",
            "id": "mf-cache",
            "method": "getAssetsByAuthority",
            "params": {"authorityAddress": UPDATE_AUTHORITY, "page": page, "limit": 1000},
        }
        try:
            r = SESSION.post(HELIUS_DAS_URL, json=payload, timeout=45)
            r.raise_for_status()
        except Exception as e:
            print(f"[CACHE] Error on page {page}: {e}")
            break

        items = (r.json().get("result") or {}).get("items", []) or []
        if not items:
            break

        for asset in items:
            content = (asset.get("content") or {})
            meta    = (content.get("metadata") or {})
            name    = meta.get("name") or asset.get("name") or ""
            symbol  = (meta.get("symbol") or "").upper()
            nm      = name.lower().strip()

            if ("mindfolk" not in nm) and (symbol != "MNDFLK"):
                continue

            m = tail_num.search(nm) or re.search(r'0*(\d+)\s*$', nm)
            if not m:
                continue

            try:
                number = int(m.group(1))
            except Exception:
                continue

            img_cands = extract_image_candidates_from_asset(asset)
            if img_cands:
                NFT_CACHE[number] = img_cands
                cached += 1

        page += 1
        await asyncio.sleep(0.05)

    print(f"[CACHE] Cached {cached} Mindfolk NFTs.")

# ---------------- Cross-message de-dup (per message) ----------------
LOCK_DIR = "/tmp" if os.name != "nt" else os.getenv("TEMP", ".")

def acquire_message_lock(message_id: int, ttl_seconds: int = 10) -> bool:
    path = os.path.join(LOCK_DIR, f"mfbot_{message_id}.lock")
    now = time.time()
    try:
        if os.path.exists(path) and (now - os.path.getmtime(path) > ttl_seconds):
            os.remove(path)
    except Exception:
        pass
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(now).encode())
        os.close(fd)
        return True
    except OSError as e:
        if e.errno == errno.EEXIST:
            return False
        raise

def release_message_lock(message_id: int):
    path = os.path.join(LOCK_DIR, f"mfbot_{message_id}.lock")
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass

# ---------------- Helpers ----------------
def parse_mindfolk_number(arg: str) -> int | None:
    if not arg: return None
    s = arg.strip()
    m = re.search(r'(\d+)\s*$', s)
    if not m: return None
    try: return int(m.group(1))
    except Exception: return None

def parse_numbers(arg: str) -> List[int]:
    raw = re.split(r"[,\s]+", arg.strip())
    out = []
    for tok in raw:
        if not tok: continue
        m = re.search(r'(\d+)$', tok)
        if m: out.append(int(m.group(1)))
    # dedupe preserve order, cap to 9
    seen, uniq = set(), []
    for n in out:
        if n not in seen:
            seen.add(n); uniq.append(n)
    return uniq[:9]

def get_max_upload_bytes(ctx) -> int:
    try:
        return getattr(ctx.guild, "filesize_limit", 8 * 1024 * 1024) or 8 * 1024 * 1024
    except Exception:
        return 8 * 1024 * 1024

def compress_image_for_discord(data: bytes, max_bytes: int) -> bytes | None:
    try:
        im = Image.open(io.BytesIO(data))
    except Exception:
        return None

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        bg = Image.new("RGB", im.size, (0, 0, 0))  # black background for any transparency
        bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").split()[-1])
        im = bg.convert("RGB")
    else:
        im = im.convert("RGB")

    max_dim = 4096
    if max(im.size) > max_dim:
        scale = max_dim / float(max(im.size))
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS)

    for quality in (90, 82, 74, 66, 58, 50, 42, 34):
        bio = io.BytesIO()
        im.save(bio, format="JPEG", quality=quality, optimize=True, progressive=True)
        if bio.tell() <= max_bytes:
            return bio.getvalue()
        if max(im.size) > 600:
            im = im.resize((int(im.width*0.88), int(im.height*0.88)), Image.LANCZOS)
    return None

def fetch_image_bytes_by_number(number: int) -> Tuple[bytes | None, str | None]:
    candidates = NFT_CACHE.get(number)
    if not candidates:
        return None, None
    resp = http_get_first_ok(candidates, timeout=12, retries_per_url=1)
    if not resp:
        return None, None
    return resp.content, resp.url

# ---- LANDSCAPE-first grid + centered last row ----
def choose_rows_cols(n: int) -> tuple[int, int]:
    """
    Force landscape: prefer more columns than rows.
    - 1..4  -> 1 row
    - 5..9  -> 2 rows
    Columns = ceil(n / rows).
    """
    rows = 1 if n <= 4 else 2
    cols = math.ceil(n / rows)
    return rows, cols

def layout_positions(n: int, rows: int, cols: int) -> List[Tuple[int, float]]:
    """
    Return tile positions (row, col_float) for each image,
    filling row by row, centering the last row horizontally if shorter.
    """
    positions = []
    full_rows = n // cols
    last_row_count = n % cols
    for r in range(rows):
        if r < full_rows:
            count = cols
            left_offset = 0.0
        else:
            count = last_row_count if last_row_count != 0 else cols
            left_offset = (cols - count) / 2.0
        for c in range(count):
            positions.append((r, left_offset + c))
        if len(positions) >= n:
            break
    return positions

def fit_square_fill(im: Image.Image, size: int) -> Image.Image:
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA")
    return ImageOps.fit(im, (size, size), method=Image.LANCZOS, centering=(0.5, 0.5)).convert("RGB")

def new_font(preferred_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for fn in ("Arial.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(fn, preferred_size)
        except Exception:
            continue
    return ImageFont.load_default()

# ---------- Starry visuals ----------
def make_starry_banner(width: int, height: int, text: str = "Mindfolk Kingdom") -> Image.Image:
    banner = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(banner)

    # Denser stars for banner
    star_count = max(150, int(width * 0.12))
    for _ in range(star_count):
        x = random.randint(0, width-1)
        y = random.randint(0, height-1)
        brightness = random.randint(180, 255)
        r = random.choice([1, 1, 1, 2])
        draw.ellipse((x-r, y-r, x+r, y+r), fill=(brightness, brightness, brightness))

    banner = banner.filter(ImageFilter.GaussianBlur(radius=0.5))
    draw = ImageDraw.Draw(banner)

    font = new_font(int(height * 0.55))
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    except Exception:
        tw, th = draw.textsize(text, font=font)

    tx = (width - tw) // 2
    ty = (height - th) // 2 - 1
    draw.text((tx+1, ty+1), text, font=font, fill=(0, 0, 0))      # subtle shadow
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255))    # white
    return banner

def make_starry_field(width: int, height: int) -> Image.Image:
    """
    Subtle star field for the collage area (less dense than banner).
    """
    field = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(field)

    star_count = max(80, int(width * 0.06))  # lighter density than banner
    for _ in range(star_count):
        x = random.randint(0, width-1)
        y = random.randint(0, height-1)
        brightness = random.randint(160, 230)
        r = random.choice([1, 1, 1, 1, 2])   # mostly small
        draw.ellipse((x-r, y-r, x+r, y+r), fill=(brightness, brightness, brightness))

    field = field.filter(ImageFilter.GaussianBlur(radius=0.4))
    return field

# ---------------- Permission helpers ----------------
REQUIRED_PERMS = (
    "view_channel",
    "read_message_history",
    "send_messages",
    "attach_files",
    "embed_links",
)

def has_required_perms(ctx: commands.Context) -> bool:
    p = ctx.channel.permissions_for(ctx.guild.me)
    ok = all(getattr(p, k, False) for k in REQUIRED_PERMS)
    # Threads may need this extra perm on some servers
    if ctx.channel.type in (
        discord.ChannelType.public_thread,
        discord.ChannelType.private_thread,
        getattr(discord.ChannelType, "news_thread", None),
    ):
        ok = ok and getattr(p, "send_messages_in_threads", True)
    return ok

async def safe_typing(ctx: commands.Context):
    try:
        return ctx.typing()
    except discord.Forbidden:
        class NullAsyncCtx:
            async def __aenter__(self): return None
            async def __aexit__(self, exc_type, exc, tb): return False
        return NullAsyncCtx()

# ---------------- Commands ----------------
command_lock = asyncio.Lock()
SERVED_MESSAGES = set()

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (id={bot.user.id})")
    await build_cache()
    print("Ready.")

@bot.command(help="Send exactly one raw Mindfolk image. Usage: !nft <number or '#123'>")
@commands.cooldown(1, 3, commands.BucketType.user)
async def nft(ctx, *, query: str):
    if not acquire_message_lock(ctx.message.id, 10): return
    if ctx.message.id in SERVED_MESSAGES:
        release_message_lock(ctx.message.id); return
    SERVED_MESSAGES.add(ctx.message.id)

    if not has_required_perms(ctx):
        try:
            return await ctx.author.send(
                f"I’m missing permissions in #{ctx.channel.name}. "
                "Please allow: View Channel, Read Message History, Send Messages, "
                "Attach Files, and Embed Links."
            )
        except Exception:
            return

    try:
        async with command_lock:
            async with await safe_typing(ctx):
                m = re.search(r'(\d+)\s*$', query.strip())
                number = int(m.group(1)) if m else None
                if number is None:
                    await ctx.send("Please provide a number, e.g. `!nft 123` or `!nft #123`.")
                    return

                data, final_url = fetch_image_bytes_by_number(number)
                if not data:
                    await ctx.send(f"No image found for Mindfolk #{number}. Try `!rebuild` then retry.")
                    return

                limit = get_max_upload_bytes(ctx)
                content = data if len(data) <= limit else (compress_image_for_discord(data, limit) or None)
                if not content:
                    await ctx.send(f"Image for #{number} is too large. Link: {final_url}")
                    return

                await ctx.send(file=discord.File(io.BytesIO(content), filename=f"mindfolk_{number}.jpg"))
    finally:
        release_message_lock(ctx.message.id)

@bot.command(help="Create a tight collage (1–9 numbers), landscape-first, last row centered, starry banner above, starry collage background.")
@commands.cooldown(1, 6, commands.BucketType.user)
async def collage(ctx, *, numbers: str):
    if not acquire_message_lock(ctx.message.id, 10): return
    if ctx.message.id in SERVED_MESSAGES:
        release_message_lock(ctx.message.id); return
    SERVED_MESSAGES.add(ctx.message.id)

    if not has_required_perms(ctx):
        try:
            return await ctx.author.send(
                f"I’m missing permissions in #{ctx.channel.name}. "
                "Please allow: View Channel, Read Message History, Send Messages, "
                "Attach Files, Embed Links, and (if in a thread) Send Messages in Threads."
            )
        except Exception:
            return

    try:
        async with command_lock:
            async with await safe_typing(ctx):
                # Parse & dedupe, cap 9
                raw = re.split(r"[,\s]+", numbers.strip())
                nums = []
                seen = set()
                for tok in raw:
                    if not tok: continue
                    m = re.search(r'(\d+)$', tok)
                    if not m: continue
                    n = int(m.group(1))
                    if n not in seen:
                        seen.add(n); nums.append(n)
                    if len(nums) >= 9: break

                if not nums:
                    await ctx.send("Provide 1–9 numbers, e.g. `!collage 101 202 303`.")
                    return

                n = len(nums)
                rows, cols = choose_rows_cols(n)  # LANDSCAPE-FIRST (1 row up to 4, then 2 rows)
                tile = 720 if n <= 3 else (640 if n <= 6 else 520)

                # Load & square-fit images
                images, missing = [], []
                for number in nums:
                    data, _ = fetch_image_bytes_by_number(number)
                    if not data:
                        missing.append(number); continue
                    try:
                        im = Image.open(io.BytesIO(data))
                        im = fit_square_fill(im, tile)
                        images.append(im)
                    except Exception:
                        missing.append(number)

                if not images:
                    await ctx.send("Could not fetch any of the requested images. Try `!rebuild` and retry.")
                    return

                # Canvas size (collage area)
                W, H = cols * tile, rows * tile

                # Starry collage background (fills any gaps when centering last row)
                collage_bg = make_starry_field(W, H)

                # Compute centered positions (in pixels) for each image
                positions = layout_positions(n, rows, cols)  # list of (row, col_float)
                for im, (rr, cc_float) in zip(images, positions):
                    x = int(cc_float * tile)
                    y = int(rr * tile)
                    collage_bg.paste(im, (x, y))

                # Starry banner ABOVE (no overlap)
                banner_h = max(90, min(180, int(H * 0.12)))
                banner = make_starry_banner(W, banner_h, text="Mindfolk Kingdom")

                # Merge banner + collage
                final_img = Image.new("RGB", (W, banner_h + H), (0, 0, 0))
                final_img.paste(banner, (0, 0))
                final_img.paste(collage_bg, (0, banner_h))

                # Save/compress for Discord
                out = io.BytesIO()
                final_img.save(out, format="JPEG", quality=85, optimize=True, progressive=True)
                content = out.getvalue()

                limit = get_max_upload_bytes(ctx)
                if len(content) > limit:
                    shrunk = compress_image_for_discord(content, limit)
                    content = shrunk if shrunk else content

                filename = f"mindfolk_collage_{int(time.time())}.jpg"
                await ctx.send(file=discord.File(io.BytesIO(content), filename=filename))
                if missing:
                    await ctx.send(f"Skipped {len(missing)} failed numbers: {', '.join(map(str, missing))}")
    finally:
        release_message_lock(ctx.message.id)

@bot.command(help="Rebuild the Mindfolk cache from Helius (admin only).")
@commands.has_permissions(administrator=True)
async def rebuild(ctx):
    async with await safe_typing(ctx):
        await build_cache()
    await ctx.send("Cache rebuilt.")

@bot.command()
async def ping(ctx):
    await ctx.send("pong")

# --------- Diagnostics: list channel perms ----------
@bot.command(help="Show the bot's permissions in this channel.")
async def permcheck(ctx):
    p = ctx.channel.permissions_for(ctx.guild.me)
    labels = [
        ("view_channel", "View Channel"),
        ("read_message_history", "Read Message History"),
        ("send_messages", "Send Messages"),
        ("attach_files", "Attach Files"),
        ("embed_links", "Embed Links"),
        ("send_messages_in_threads", "Send Messages in Threads"),
    ]
    lines = []
    for attr, label in labels:
        has = getattr(p, attr, False)
        lines.append(f"{'✅' if has else '❌'} {label}")
    await ctx.send("\n".join(lines))

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)