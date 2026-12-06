"""Download one Instagram reel/post and extract what's needed to understand it:
metadata + caption, key frames (contact sheet), on-screen text (OCR) and a speech transcript."""
import json, os, re, subprocess, sys, glob, datetime
url = sys.argv[1].strip(); user = (sys.argv[2] if len(sys.argv) > 2 else "").strip().lstrip("@")
OUT = "out"; os.makedirs(OUT, exist_ok=True)
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
A = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
info = {"url": url}
m = re.search(r"instagram\.com/(?:[\w.]+/)?(?:reel|reels|p|tv)/([\w-]+)", url)
if m:
    code = m.group(1); info["shortcode"] = code
    try:
        n = 0
        for c in code[:11]: n = n * 64 + A.index(c)
        info["posted_ist_from_code"] = datetime.datetime.fromtimestamp(((n >> 23) + 1314220021721) / 1000, IST).strftime("%d %b %Y %I:%M %p IST")
    except ValueError:
        pass
video = os.path.join(OUT, "reel.mp4")
r = subprocess.run(["yt-dlp", "-q", "--no-warnings", "-f", "mp4/bestvideo*+bestaudio/best", "--merge-output-format", "mp4",
                    "--write-info-json", "-o", os.path.join(OUT, "reel.%(ext)s"), url], capture_output=True, text=True)
info["download"] = "yt-dlp" if os.path.exists(video) else f"yt-dlp failed: {r.stderr.strip()[-300:]}"
for p in glob.glob(os.path.join(OUT, "*.info.json")):
    j = json.load(open(p))
    for k in ("uploader", "uploader_id", "channel", "description", "title", "duration", "like_count", "comment_count",
              "view_count", "timestamp", "width", "height"):
        if j.get(k) not in (None, ""): info[k] = j[k]
    os.remove(p)
if not os.path.exists(video) and os.environ.get("HN_ACCESS_TOKEN") and info.get("shortcode"):
    # fallback: official API (works for business/creator accounts)
    import requests
    T = os.environ["HN_ACCESS_TOKEN"]; G = "https://graph.facebook.com/v27.0/17841451199740926"
    cands = [user] if user else []
    try:
        html = requests.get(f"https://www.instagram.com/reel/{info['shortcode']}/", timeout=30,
                            headers={"User-Agent": "facebookexternalhit/1.1"}).text
        cands += re.findall(r'"username":"([\w.]+)"', html)[:1] + re.findall(r'@([\w.]+) on Instagram', html)[:1]
    except Exception:
        pass
    for u in dict.fromkeys(c for c in cands if c):
        f = f"business_discovery.username({u}){{username,media.limit(60){{caption,media_url,permalink,timestamp,like_count,comments_count,media_type}}}}"
        j = requests.get(G, params={"fields": f, "access_token": T}, timeout=60).json()
        for md in j.get("business_discovery", {}).get("media", {}).get("data", []):
            if info["shortcode"] in md.get("permalink", ""):
                info.update({"uploader": u, "description": md.get("caption", ""), "like_count": md.get("like_count"),
                             "comment_count": md.get("comments_count"), "api_timestamp": md.get("timestamp")})
                if md.get("media_url"):
                    open(video, "wb").write(requests.get(md["media_url"], timeout=120).content)
                    info["download"] = "instagram api"
                break
        if os.path.exists(video): break
if os.path.exists(video):
    pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                                    "-of", "json", video], capture_output=True, text=True).stdout)
    dur = float(pr["format"]["duration"]); info["duration"] = round(dur, 1)
    info["has_audio"] = any(s["codec_type"] == "audio" for s in pr["streams"])
    n = 12 if dur > 12 else max(4, int(dur))
    for i in range(n):
        t = dur * (i + 0.5) / n
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1",
                        "-vf", "scale=540:-2", os.path.join(OUT, f"frame_{i:02d}_{t:05.1f}s.jpg")])
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vf",
                    f"fps={n}/{dur:.2f},scale=240:-2,tile=6x{(n + 5) // 6}", "-frames:v", "1", os.path.join(OUT, "contact_sheet.jpg")])
    # on-screen text
    texts = []
    for p in sorted(glob.glob(os.path.join(OUT, "frame_*.jpg"))):
        tsv = subprocess.run(["tesseract", p, "-", "-l", "eng+hin", "--psm", "11", "tsv"], capture_output=True, text=True).stdout
        words = []
        for row in tsv.splitlines()[1:]:
            c = row.split("\t")
            if len(c) == 12 and c[11].strip() and float(c[10]) >= 80 and len(c[11].strip()) >= 3 \
                    and re.search(r"[A-Za-z0-9\u0900-\u097F]{3}", c[11]):
                words.append(c[11].strip())
        t = " ".join(words)
        if t: texts.append(f"[{os.path.basename(p)[9:15]}] {t}")
    open(os.path.join(OUT, "onscreen_text.txt"), "w").write("\n".join(texts))
    # speech
    if info["has_audio"]:
        try:
            from faster_whisper import WhisperModel
            model = WhisperModel("small", compute_type="int8")
            import numpy as np   # decode with ffmpeg (avoids PyAV version clashes)
            pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", video, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                                 capture_output=True).stdout
            audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
            segs, inf = model.transcribe(audio, vad_filter=True)
            lang = inf.language
            if lang in ("pa", "ur", "ne", "mr", "sd", "gu", "bn", "sa"):   # Haryanvi/Hindi speech is often misdetected
                lang = "hi"
                segs, inf = model.transcribe(audio, vad_filter=True, language="hi")
            lines = [f"[{s.start:5.1f}s] {s.text.strip()}" for s in segs]
            info["speech_language"] = lang
            tr = ""
            if inf.language != "en" and lines:
                segs2, _ = model.transcribe(audio, vad_filter=True, task="translate", language=lang)
                tr = "\n\n--- English translation ---\n" + "\n".join(f"[{s.start:5.1f}s] {s.text.strip()}" for s in segs2)
            open(os.path.join(OUT, "transcript.txt"), "w").write(("\n".join(lines) or "(no speech detected - music only)") + tr)
        except Exception as e:
            open(os.path.join(OUT, "transcript.txt"), "w").write(f"(transcription failed: {e})")
    if info.get("has_audio"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vn", "-c:a", "libmp3lame", "-b:a", "192k", os.path.join(OUT, "audio.mp3")])
    os.makedirs(os.path.join(OUT, "fine"), exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-t", "4.5", "-i", video, "-vf", "fps=15,scale=360:-2",
                    "-q:v", "4", os.path.join(OUT, "fine", "f_%03d.jpg")])
    os.remove(video)
json.dump(info, open(os.path.join(OUT, "info.json"), "w"), indent=1, ensure_ascii=False, default=str)
print(json.dumps(info, indent=1, ensure_ascii=False, default=str)[:3000])
