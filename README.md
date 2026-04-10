# server_watch_metrics

webカメラ画像を定期取得し、直前フレームとの差分をPrometheusメトリクスとして公開するサービスです。

## 起動方法

```bash
docker compose up --build
```

起動後に以下へアクセスできます。

- `http://localhost:8000/metrics`

## 主なメトリクス

- `camera_up`: 直近のフレーム取得が成功していれば `1`
- `camera_motion_detected`: フレーム差分が閾値以上なら `1`、そうでなければ `0`
- `camera_frame_diff_score`: 直前フレームとの平均絶対差分
- `camera_last_success_unixtime`: 最後に正常処理できた時刻
- `camera_fetch_errors_total`: 取得または画像デコード失敗の累計

## 調整可能な環境変数

- `CAMERA_URL`: 取得先URL
- `POLL_INTERVAL_SECONDS`: フレーム取得間隔
- `REQUEST_TIMEOUT_SECONDS`: HTTPタイムアウト秒数
- `DIFF_THRESHOLD`: 差分検知の閾値
- `RESIZE_WIDTH`, `RESIZE_HEIGHT`: 差分計算用リサイズサイズ
- `METRICS_PORT`: HTTP待受ポート
- `LOG_LEVEL`: ログレベル