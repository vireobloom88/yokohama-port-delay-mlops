import csv
import gzip
import http.cookiejar
import io
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import boto3

JST = timezone(timedelta(hours=9))
TOP_URL = "https://www.port.city.yokohama.lg.jp/APP/Pcom0010OpenIndex_acce"
MENU_URL = "https://www.port.city.yokohama.lg.jp/APP/Pves0030InPlanGet_acce"
CSV_URL = "https://www.port.city.yokohama.lg.jp/APP/Pves0040InPlanCsv"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

s3 = boto3.client("s3")
BUCKET_NAME = os.environ["S3_BUCKET_NAME"]


def fetch_port_schedule_records(start_dt: datetime, end_dt: datetime, snapshot_iso: str) -> list[dict]:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [
        ("User-Agent", USER_AGENT),
        ("Referer", TOP_URL),
    ]

    # 1. トップページアクセス（セッション確立）
    with opener.open(TOP_URL, timeout=15) as r1:
        r1.read()

    # 2. 入出港予定船情報照会（抽出条件画面）へ遷移
    menu_data = urllib.parse.urlencode({
        "hid_sessionid": "",
        "hid_gamenid": "Jyoho03",
        "hid_userid": "",
        "i_Dummy_fontsize": "",
        "i_Dummy_color": "",
    }).encode("utf-8")
    req2 = urllib.request.Request(MENU_URL, data=menu_data, method="POST")
    with opener.open(req2, timeout=15) as r2:
        r2.read()

    # 3. 抽出条件（前日〜3日後）をPOSTしてCSVを取得
    csv_payload = urllib.parse.urlencode({
        "hid_sessionid": "",
        "hid_gamenid": "Jyoho04",
        "hid_userid": "",
        "cbo_cberth": "",
        "txt_cetay": f"{start_dt.year}",
        "txt_cetam": f"{start_dt.month:02d}",
        "txt_cetad": f"{start_dt.day:02d}",
        "txt_cetatoy": f"{end_dt.year}",
        "txt_cetatom": f"{end_dt.month:02d}",
        "txt_cetatod": f"{end_dt.day:02d}",
        "cbo_status": "",
        "txt_callsign": "",
        "txt_vesselname": "",
        "i_Dummy_fontsize": "",
        "i_Dummy_color": "",
    }).encode("utf-8")

    req3 = urllib.request.Request(
        CSV_URL,
        data=csv_payload,
        headers={"Referer": MENU_URL},
        method="POST",
    )
    with opener.open(req3, timeout=25) as r3:
        raw_bytes = r3.read()

    try:
        csv_text = raw_bytes.decode("cp932")
    except UnicodeDecodeError:
        csv_text = raw_bytes.decode("utf-8-sig", errors="replace")

    reader = csv.DictReader(io.StringIO(csv_text))
    records = []
    for row in reader:
        cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k is not None}
        cleaned["snapshot_timestamp_jst"] = snapshot_iso
        records.append(cleaned)

    return records


def lambda_handler(event, context):
    now_jst = datetime.now(JST)
    snapshot_iso = now_jst.isoformat()

    # 前日(-1日) 〜 3日後(+3日) の入出港予定・実績スナップショットを取得
    start_dt = now_jst - timedelta(days=1)
    end_dt = now_jst + timedelta(days=3)

    records = fetch_port_schedule_records(start_dt, end_dt, snapshot_iso)

    date_str = now_jst.strftime("%Y-%m-%d")
    time_str = now_jst.strftime("%H%M")
    s3_key = f"port_schedule/dt={date_str}/{time_str}.jsonl.gz"

    jsonl_bytes = ("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n").encode("utf-8")
    gz_bytes = gzip.compress(jsonl_bytes)

    s3.put_object(
        Bucket=BUCKET_NAME,
        Key=s3_key,
        Body=gz_bytes,
        ContentType="application/x-ndjson",
        ContentEncoding="gzip",
    )

    print(f"Saved {len(records)} port schedule records to s3://{BUCKET_NAME}/{s3_key}")
    return {"statusCode": 200, "s3_key": s3_key, "record_count": len(records)}
