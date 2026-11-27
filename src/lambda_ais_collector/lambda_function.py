import asyncio
import datetime
import gzip
import json
import os
import socket
import time
import boto3
import websockets

s3 = boto3.client("s3")
BUCKET_NAME = os.environ["S3_BUCKET_NAME"]
AIS_API_KEY = os.environ["AISSTREAM_API_KEY"]

# 東京湾〜伊豆大島沖の矩形（[南西緯度, 南西経度], [北東緯度, 北東経度]）
BOUNDING_BOX = [[[34.7, 139.4], [35.6, 140.1]]]
LISTEN_SECONDS = 370  # 6分10秒（6分周期のコールサイン・IMO番号も確実に捕捉）


async def collect_ais():
    ships = {}
    subscribe_msg = {
        "APIKey": AIS_API_KEY,
        "BoundingBoxes": BOUNDING_BOX,
        "FilterMessageTypes": ["PositionReport", "ShipStaticData"],
    }

    for attempt in range(1, 4):
        try:
            async with websockets.connect(
                "wss://stream.aisstream.io/v0/stream",
                open_timeout=30,
                family=socket.AF_INET,  # IPv6ハング回避（Colab検証済み）
            ) as ws:
                await ws.send(json.dumps(subscribe_msg))
                deadline = time.monotonic() + LISTEN_SECONDS

                while time.monotonic() < deadline:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                        data = json.loads(raw)
                        msg_type = data.get("MessageType")
                        meta = data.get("MetaData", {})
                        mmsi = meta.get("MMSI")
                        if not mmsi:
                            continue

                        rec = ships.setdefault(mmsi, {
                            "mmsi": mmsi,
                            "ship_name": (meta.get("ShipName") or "").strip(),
                            "call_sign": None,
                            "imo": None,
                            "ship_type": None,
                            "destination": None,
                            "lat": None,
                            "lon": None,
                            "sog": None,
                            "cog": None,
                            "nav_status": None,
                            "time_utc": meta.get("time_utc"),
                        })

                        if msg_type == "PositionReport":
                            pos = data["Message"]["PositionReport"]
                            sog = pos.get("Sog")
                            cog = pos.get("Cog")
                            rec["lat"] = pos.get("Latitude")
                            rec["lon"] = pos.get("Longitude")
                            rec["sog"] = None if sog == 102.3 else sog  # 102.3は不明ダミー値
                            rec["cog"] = None if cog == 360.0 else cog  # 360は不明ダミー値
                            rec["nav_status"] = pos.get("NavigationalStatus")
                            rec["time_utc"] = meta.get("time_utc")

                        elif msg_type == "ShipStaticData":
                            st = data["Message"]["ShipStaticData"]
                            rec["call_sign"] = (st.get("CallSign") or "").strip() or rec["call_sign"]
                            rec["imo"] = st.get("ImoNumber") or rec["imo"]
                            rec["ship_type"] = st.get("Type") or rec["ship_type"]
                            rec["destination"] = (st.get("Destination") or "").strip() or rec["destination"]

                    except asyncio.TimeoutError:
                        continue

                return list(ships.values())

        except Exception as e:
            print(f"Attempt {attempt} failed: {type(e).__name__}: {e}")
            if attempt < 3:
                await asyncio.sleep(5)
            else:
                raise


def lambda_handler(event, context):
    records = asyncio.run(collect_ais())
    if not records:
        print("No records collected.")
        return {"count": 0}

    jst = datetime.timezone(datetime.timedelta(hours=9))
    now = datetime.datetime.now(jst)
    key = f"ais/dt={now:%Y-%m-%d}/{now:%H%M}.jsonl.gz"

    jsonl_bytes = "\n".join(json.dumps(r, ensure_ascii=False) for r in records).encode("utf-8")
    compressed = gzip.compress(jsonl_bytes)

    s3.put_object(Bucket=BUCKET_NAME, Key=key, Body=compressed, ContentType="application/gzip")
    print(f"Saved {len(records)} ships to s3://{BUCKET_NAME}/{key}")
    return {"count": len(records), "key": key}
