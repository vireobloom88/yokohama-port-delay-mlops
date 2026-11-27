import gzip
import json
import os
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

JST = timezone(timedelta(hours=9))
STATION_ID = "46106"  # 横浜地方気象台
WIND_DIRS = [
    "静穏", "北北東", "北東", "東北東", "東", "東南東", "南東", "南南東",
    "南", "南南西", "南西", "西南西", "西", "西北西", "北西", "北北西", "北"
]

s3 = boto3.client("s3")
BUCKET_NAME = os.environ["S3_BUCKET_NAME"]


def fetch_amedas_records(start_dt: datetime, end_dt: datetime) -> list[dict]:
    block_start = start_dt.replace(hour=(start_dt.hour // 3) * 3, minute=0, second=0, microsecond=0)
    records = []
    curr = block_start

    while curr <= end_dt:
        url = f"https://www.jma.go.jp/bosai/amedas/data/point/{STATION_ID}/{curr.strftime('%Y%m%d_%H')}.json"
        try:
            with urllib.request.urlopen(url, timeout=10) as res:
                data = json.loads(res.read().decode("utf-8"))
                for ts_str, vals in data.items():
                    obs_dt = datetime.strptime(ts_str, "%Y%m%d%H%M%S").replace(tzinfo=JST)
                    if start_dt <= obs_dt <= end_dt:
                        def get_val(key):
                            return vals[key][0] if key in vals and vals[key] is not None else None

                        w_dir_code = get_val("windDirection")
                        records.append({
                            "timestamp_jst": obs_dt.isoformat(),
                            "temp_c": get_val("temp"),
                            "precipitation_10m": get_val("precipitation10m"),
                            "wind_speed_ms": get_val("wind"),
                            "wind_dir_code": w_dir_code,
                            "wind_dir": WIND_DIRS[w_dir_code] if isinstance(w_dir_code, int) else None,
                            "max_gust_ms": get_val("gust"),
                            "pressure_hpa": get_val("pressure"),
                            "sea_pressure_hpa": get_val("normalPressure"),
                            "humidity_pct": get_val("humidity"),
                        })
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print(f"HTTP error for {url}: {e.code}")
        except Exception as e:
            print(f"Error fetching {url}: {e}")

        curr += timedelta(hours=3)

    return records


def merge_and_save_by_date(records: list[dict]) -> dict[str, int]:
    """日付パーティションごとに既存S3ファイルとマージ・重複排除して保存する（冪等処理）"""
    by_date = defaultdict(dict)
    for r in records:
        date_str = r["timestamp_jst"][:10]  # YYYY-MM-DD
        by_date[date_str][r["timestamp_jst"]] = r

    saved_counts = {}
    for date_str, new_map in by_date.items():
        s3_key = f"weather/dt={date_str}/amedas_{STATION_ID}.jsonl.gz"
        merged_map = {}

        # 既存ファイルがあれば読み込んでマージ
        try:
            obj = s3.get_object(Bucket=BUCKET_NAME, Key=s3_key)
            existing_text = gzip.decompress(obj["Body"].read()).decode("utf-8")
            for line in existing_text.strip().splitlines():
                if line:
                    item = json.loads(line)
                    merged_map[item["timestamp_jst"]] = item
        except ClientError as e:
            if e.response["Error"]["Code"] != "NoSuchKey":
                raise

        merged_map.update(new_map)
        sorted_records = [merged_map[k] for k in sorted(merged_map.keys())]

        jsonl_bytes = ("\n".join(json.dumps(r, ensure_ascii=False) for r in sorted_records) + "\n").encode("utf-8")
        gz_bytes = gzip.compress(jsonl_bytes)

        s3.put_object(
            Bucket=BUCKET_NAME,
            Key=s3_key,
            Body=gz_bytes,
            ContentType="application/x-ndjson",
            ContentEncoding="gzip",
        )
        saved_counts[s3_key] = len(sorted_records)

    return saved_counts


def lambda_handler(event, context):
    now_jst = datetime.now(JST)
    # 過去48時間分を取得して自動バックフィル＆欠損補完（eventでlookback_hours指定も可）
    lookback_hours = int(event.get("lookback_hours", 48)) if isinstance(event, dict) else 48
    start_jst = now_jst - timedelta(hours=lookback_hours)

    records = fetch_amedas_records(start_jst, now_jst)
    saved = merge_and_save_by_date(records)
    print(f"Fetched {len(records)} records. Saved summary: {saved}")
    return {"statusCode": 200, "saved": saved}
