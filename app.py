import logging
import os
import threading
import time
from io import BytesIO

import numpy as np
import requests
from flask import Flask, Response
from PIL import Image, UnidentifiedImageError
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)


CAMERA_URL = os.getenv("CAMERA_URL", "http://192.168.10.20:8080/?action=stream")
POLL_INTERVAL_SECONDS = float(os.getenv("POLL_INTERVAL_SECONDS", "1.0"))
REQUEST_TIMEOUT_SECONDS = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "10.0"))
DIFF_THRESHOLD = float(os.getenv("DIFF_THRESHOLD", "8.0"))
RESIZE_WIDTH = int(os.getenv("RESIZE_WIDTH", "160"))
RESIZE_HEIGHT = int(os.getenv("RESIZE_HEIGHT", "120"))
METRICS_PORT = int(os.getenv("METRICS_PORT", "8000"))


app = Flask(__name__)

camera_up = Gauge("camera_up", "1 if the camera frame could be fetched successfully")
camera_motion_detected = Gauge(
    "camera_motion_detected",
    "1 if the latest frame differs from the previous frame beyond the configured threshold",
)
camera_frame_diff_score = Gauge(
    "camera_frame_diff_score",
    "Mean absolute pixel difference between the latest two processed grayscale frames",
)
camera_last_success_unixtime = Gauge(
    "camera_last_success_unixtime",
    "Unix timestamp of the last successfully processed frame",
)
camera_fetch_errors_total = Counter(
    "camera_fetch_errors_total",
    "Total number of failed camera fetch or decode attempts",
)
camera_processed_frames_total = Counter(
    "camera_processed_frames_total",
    "Total number of successfully processed frames",
)


class FrameDiffer:
    """カメラフレームを取得し、直前フレームとの差分を継続的に計算するクラス。"""

    def __init__(self) -> None:
        """フレーム差分計算に必要な状態とHTTPセッションを初期化する。"""
        self._lock = threading.Lock()
        self._previous_frame: np.ndarray | None = None
        self._session = requests.Session()

    def run_forever(self) -> None:
        """フレーム取得と差分計算を定期実行し、結果をメトリクスへ反映する。"""
        logger.info("Starting frame monitor: url=%s interval=%.2fs threshold=%.2f", CAMERA_URL, POLL_INTERVAL_SECONDS, DIFF_THRESHOLD)
        # 一定間隔でフレーム取得と差分更新を繰り返す。
        while True:
            started_at = time.monotonic()
            try:
                image_bytes = self._fetch_frame_bytes()
                frame = self._decode_frame(image_bytes)
                diff_score, motion = self._update_diff(frame)

                camera_up.set(1)
                camera_frame_diff_score.set(diff_score)
                camera_motion_detected.set(1 if motion else 0)
                camera_last_success_unixtime.set_to_current_time()
                camera_processed_frames_total.inc()

                logger.debug("Processed frame diff_score=%.4f motion=%s", diff_score, motion)
            except Exception as exc:
                camera_up.set(0)
                camera_fetch_errors_total.inc()
                logger.warning("Failed to fetch/process frame: %s", exc)

            elapsed = time.monotonic() - started_at
            sleep_seconds = max(POLL_INTERVAL_SECONDS - elapsed, 0.0)
            time.sleep(sleep_seconds)

    def _fetch_frame_bytes(self) -> bytes:
        """カメラのHTTPレスポンスから単一フレーム分の画像バイト列を取り出す。"""
        response = self._session.get(
            CAMERA_URL,
            timeout=REQUEST_TIMEOUT_SECONDS,
            stream=True,
        )
        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "").lower()
        if "multipart" in content_type:
            return self._read_first_jpeg_from_stream(response)

        body = response.content
        if not body:
            raise ValueError("camera response body was empty")
        return body

    def _read_first_jpeg_from_stream(self, response: requests.Response) -> bytes:
        """MJPEGストリームから最初に読み取れた完全なJPEGフレームを抽出する。"""
        buffer = bytearray()
        # ストリームを順に読み込み、JPEGの開始位置と終了位置がそろった時点で1フレームを返す。
        for chunk in response.iter_content(chunk_size=4096):
            if not chunk:
                continue

            buffer.extend(chunk)
            jpeg_start_index = buffer.find(b"\xff\xd8")
            jpeg_end_index = buffer.find(b"\xff\xd9")
            if jpeg_start_index != -1 and jpeg_end_index != -1 and jpeg_end_index > jpeg_start_index:
                return bytes(buffer[jpeg_start_index : jpeg_end_index + 2])

            if len(buffer) > 2_000_000:
                raise ValueError("could not find a complete JPEG frame in MJPEG stream")

        raise ValueError("stream ended before a JPEG frame could be read")

    def _decode_frame(self, image_bytes: bytes) -> np.ndarray:
        """取得した画像バイト列をグレースケール配列へ変換して差分計算向けに整形する。"""
        try:
            image = Image.open(BytesIO(image_bytes)).convert("L")
        except UnidentifiedImageError as exc:
            raise ValueError("camera response was not a valid image") from exc

        resized = image.resize((RESIZE_WIDTH, RESIZE_HEIGHT))
        return np.asarray(resized, dtype=np.float32)

    def _update_diff(self, current_frame: np.ndarray) -> tuple[float, bool]:
        """前回フレームとの差分値を計算し、動き検知フラグとあわせて返す。"""
        with self._lock:
            if self._previous_frame is None:
                self._previous_frame = current_frame
                return 0.0, False

            diff_score = float(np.mean(np.abs(current_frame - self._previous_frame)))
            motion = diff_score >= DIFF_THRESHOLD
            self._previous_frame = current_frame
            return diff_score, motion


frame_differ = FrameDiffer()


@app.get("/")
def index() -> tuple[dict[str, str], int]:
    """ヘルスチェック用の簡易レスポンスを返す。"""
    return {"status": "ok", "metrics": "/metrics"}, 200


@app.get("/metrics")
def metrics() -> Response:
    """Prometheus形式のメトリクス本文を返す。"""
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


def main() -> None:
    """バックグラウンド監視スレッドとFlaskサーバーを起動する。"""
    worker = threading.Thread(target=frame_differ.run_forever, daemon=True)
    worker.start()
    app.run(host="0.0.0.0", port=METRICS_PORT)


if __name__ == "__main__":
    main()