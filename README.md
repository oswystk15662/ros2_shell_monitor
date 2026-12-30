# ROS 2 Shell Monitor

Ubuntu 24.04 / ROS 2 Jazzy 用。各シェルで起動した probe が相互に
`/ros2_shell_monitor/probe` (std_msgs/String、2 Hz、Best Effort、Volatile)
を送受信し、独立した HTTP で状態を報告する。画面は約1秒ごとに更新。
Web サーバーは Python 3 標準ライブラリのみ。probe は rclpy、std_msgs、iproute2 が必要。
デモでは Zellij と rmw_cyclonedds_cpp、rmw_fastrtps_cpp の両方を使う。

## 1台で試す

Zellij の外の端末で実行する。既に同じ名前のセッションがある場合は別名を使う。

```bash
cd ~/ros2_shell_monitor
zellij -s rosnet --new-session-with-layout "$PWD/demo.kdl"
```

Zellij 0.43.1 では `-s` と `--layout` の併用は既存セッションへのタブ追加になる。
起動済みのセッションに戻る場合は `zellij attach rosnet` を使う。

ブラウザで http://127.0.0.1:8765/ を開き、探索に数秒待つ。
4ペインでサーバー、ground、agx、mini が起動する。
全員が同じPCのネットワークを共有し、探索範囲は LOCALHOST。
AGX、Deco、船体用ワークスペース、sudo は不要。

| 操作 | 期待する結果 |
|---|---|
| 起動 | 3/3 online。ground と agx は Domain 81 / Cyclone DDS で双方向 OK。mini は Domain 82 / Fast DDS で関係する4方向が DOMAIN |
| ground の行を開く | 実際の IPv4、CIDR、マスク、OS の経路、探索設定。127.0.0.1 宛は lo |
| AGX ペインで Ctrl+C | 最終報告から4〜5秒で OFFLINE。関係する4方向が UNKNOWN |
| 同じペインで Enter で再実行 | ground ↔ agx が OK に復旧 |
| MiniPC ペインで Ctrl+C。別端末で下記のコマンドを実行 | 全6方向が OK。比較後は別端末で Ctrl+C、元のペインで Enter |

```bash
bash ~/ros2_shell_monitor/demo.sh mini 81
```

RMW だけを変えて比較するには、上の mini を停止し
`bash ~/ros2_shell_monitor/demo.sh mini 81 rmw_fastrtps_cpp` で試す。
同名の probe は必ず1つだけ起動する。終了時は別端末から
`zellij kill-session rosnet` を実行する。追加で起動した probe は個別に終了する。

## 自動テスト

起動ごとに異なる識別子で試験するため、同じドメインのデモと並行して実行できる。

```bash
cd ~/ros2_shell_monitor
source /opt/ros/jazzy/setup.bash
python3 -B test_monitor.py
```

一時ポートでサーバーと実際の ROS 2 プロセスを起動する。
正常、停止、Domain 相違、復旧の順に PASS OK / UNKNOWN / DOMAIN / OK が出る。
片方向受信、探索未成立の判定は固定データでも検査する。

## 実際のシェルで使う

サーバー側で監視する名前を列挙する（英数字と _、24文字以内）。

```bash
cd ~/ros2_shell_monitor
python3 monitor.py dashboard ground agx
```

各シェルで普段どおり source と export を済ませてから実行する。
下記は ground の例。agx 側では名前と宛先 IPv4 を変更する。
別PCの場合は次節の LAN 設定も行う。

```bash
python3 ~/ros2_shell_monitor/monitor.py probe ground --peer 192.168.1.233 > /tmp/rosnet-ground.log 2>&1 &
probe_pid=$!
# このシェルで通常の ROS コマンドを実行
# 試験終了後
kill "$probe_pid"
```

`--peer` は 経路と UDP を試験する相手の IPv4。複数指定可。DDS の探索先は変更しない。
環境変数変更後は probe も再起動する。起動スクリプト内で export する場合、
親シェルの probe はその変更を観測できない。例えば run_agx_pair.sh では
最後の exec ros2 launch の直前と同じ環境で probe を起動する。
試す際はスクリプトのコピーでパス解決に注意し、終了時に probe も停止する。

## 複数PC・Quest ブラウザ

信頼できる隔離 LAN 限定。HTTP は平文で、キーとホスト・経路・ノード情報が流れる。
インターネットには公開しない。キーはこの試験専用の英数字を使い、
サーバー、各 probe の端末で同じ値を入力する。下記 IP は例。

```bash
read -rsp 'ROSNET_KEY: ' ROSNET_KEY; echo; export ROSNET_KEY
# サーバー端末
python3 monitor.py dashboard ground agx --bind 192.168.1.10
# ground の別端末（キー入力後）
python3 monitor.py probe ground --server 192.168.1.10 --peer 192.168.1.233
# agx に monitor.py をコピーし、ROS 環境設定とキー入力後
python3 monitor.py probe agx --server 192.168.1.10 --peer 192.168.1.10
```

PC や Quest で http://192.168.1.10:8765/ を開き、同じキーを入力する。
LAN アドレスに bind した場合は同じPCからもそのアドレスを使う。
TCP 8765 の到達性と ROS 2 の通信可否は別々に確認する。ポート変更時は全員に同じ
`--port` を指定する。

## マトリクスの6段表示

サーバーと全 probe を同じバージョンで起動し、更新後はブラウザも再読み込みする。
各方向で、送信元の `--peer` のうち受信側の IPv4 一覧に一致する先頭のアドレスを使う。
複数PCでは各 probe に他の全端末の IP をそれぞれ指定する。SSH は不要。
一致がないと L1〜L4 は `?`。HTTP 報告が途絶えた場合は全段 `?`。
`N/A` はその経路で対象外の項目。

| 段 | 測定内容 | デモ ground → agx | デモ ground → mini |
|---|---|---|---|
| L1 Link | 送信側物理 NIC の ethtool Link detected。取得できなければ sysfs carrier | N/A | N/A |
| L2 Neigh | ip neigh の次ホップの状態。ルーター越しはゲートウェイまで | N/A | N/A |
| L3 Route | ip route get の出力 NIC。経路を取得できない場合は NO ROUTE | lo | lo |
| L4 UDP | 約1秒ごとの独立した UDP 試験を受信側で直近3秒以内に観測 | RX | RX |
| DDS | 受信側の ROS グラフに送信 probe の Publisher があるか | FOUND | NOT FOUND |
| ROS 2 | 試験トピックを受信したか | RX | NO RX |

ループバックではケーブルも ARP も使わない。L2 の STALE はキャッシュの鮮度が未確認で、
通信断を意味しない。エントリーがなければ `?`。L3 は OS の経路選択だけを示す。
L4 は probe ごとに OS が割り当てた UDP ポートを使用し、ファイアウォールで遮断されると
NO RX になる。DDS 用 UDP のパケットキャプチャではない。起動後は数秒待って判定する。

## 判定の読み方

行が送信元、列が受信先。シェルの online は HTTP 報告が新しいことを示す。
各セル下段の ROS 2 総合判定の変化は画面が取得した直近40件をサーバーのメモリに残す。

- OK は受信側が直近2.5秒以内に送信元の名前と起動識別子を受信。設定差があっても受信を優先する。
- DOMAIN は未受信で Domain ID が異なる。RMW 差は別途注意表示する。
- NO DISCOVERY は受信側の ROS グラフに送信 probe が見えない。探索範囲、静的 peer、DDS 設定、マルチキャストを確認する。
- NO RX は送信 probe が見えているが未受信。起動直後や停止直後にも一時的に出る。
- ROS ERROR は初期化中、例外、タイマー停止。起動前の import 失敗やプロセス終了は端末ログを参照。
- UNKNOWN は片側以上が WAIT（未報告）か OFFLINE（4秒以上報告なし）。HTTP 障害と端末停止は区別できない。

アドレスはホスト上の全 IPv4。OS 経路は ip route get の結果で、DDS の実パケット経路や
Deco の中継構成は確定できない。ノード・トピック名は各100件まで。
試験トピックの成功だけでは、実アプリの QoS、帯域、遅延、損失率は保証できない。
