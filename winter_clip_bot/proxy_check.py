import concurrent.futures
import time
import requests
import yt_dlp

SOURCES = [
    ("socks5h", "https://raw.githubusercontent.com/hproxy-com/free-proxy-list/main/socks5.txt"),
    ("http", "https://raw.githubusercontent.com/hproxy-com/free-proxy-list/main/http.txt"),
]
TEST_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
MAX_CANDIDATES = 1000

def fetch_candidates():
    found = []
    seen = set()
    for scheme, url in SOURCES:
        try:
            response = requests.get(url, timeout=20)
            response.raise_for_status()
            for line in response.text.splitlines():
                host = line.strip().split("#", 1)[0]
                if not host or ":" not in host:
                    continue
                proxy = f"{scheme}://{host}"
                if proxy not in seen:
                    seen.add(proxy)
                    found.append(proxy)
                if len(found) >= MAX_CANDIDATES:
                    return found
        except Exception as exc:
            print(f"SOURCE_ERROR {scheme}: {type(exc).__name__}: {exc}", flush=True)
    return found

def quick_check(proxy):
    try:
        start = time.monotonic()
        response = requests.get(
            "https://www.youtube.com/robots.txt",
            proxies={"http": proxy, "https": proxy},
            timeout=(4, 8),
            headers={"User-Agent": "Mozilla/5.0"},
        )
        elapsed = time.monotonic() - start
        if response.status_code == 200 and "User-agent" in response.text:
            return proxy, elapsed
    except Exception:
        pass
    return None

def extract_check(item):
    proxy, _ = item
    try:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "proxy": proxy,
            "socket_timeout": 12,
            "retries": 0,
            "extractor_retries": 0,
            "logger": QuietLogger(),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(TEST_URL, download=False)
        if info and info.get("id") == "jNQXAC9IVRw":
            return item
    except Exception:
        return None
    return None

class QuietLogger:
    def debug(self, msg):
        pass
    def warning(self, msg):
        pass
    def error(self, msg):
        pass

def main():
    candidates = fetch_candidates()
    print(f"CANDIDATES_FETCHED={len(candidates)}", flush=True)
    if not candidates:
        raise SystemExit("No proxy candidates fetched")

    with concurrent.futures.ThreadPoolExecutor(max_workers=50) as pool:
        quick = [x for x in pool.map(quick_check, candidates) if x]
    quick.sort(key=lambda x: x[1])
    print(f"YOUTUBE_ROBOTS_OK={len(quick)}", flush=True)

    # Metadata extraction is the real acceptance test. Limit concurrency to avoid
    # hammering YouTube and test the fastest 40 HTTP/SOCKS candidates only.
    shortlist = quick[:40]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        extracted = [x for x in pool.map(extract_check, shortlist) if x]
    print(f"YOUTUBE_EXTRACTION_OK={len(extracted)}", flush=True)

    # Re-test successful candidates once to reject one-off connections.
    stable = []
    for item in extracted:
        if extract_check(item):
            stable.append(item)
        if len(stable) >= 5:
            break

    if not stable:
        print("RESULT=NO_STABLE_YOUTUBE_PROXIES", flush=True)
        return

    # Prefer low-latency proxies; output only addresses that passed two full
    # yt-dlp metadata extractions through YouTube.
    stable.sort(key=lambda x: x[1])
    selected = [x[0] for x in stable[:5]]
    print(f"STABLE_COUNT={len(selected)}", flush=True)
    for proxy in selected:
        print(f"STABLE_PROXY={proxy}", flush=True)
    print("PROXY_VALUE=" + " ".join(selected), flush=True)

if __name__ == "__main__":
    main()
