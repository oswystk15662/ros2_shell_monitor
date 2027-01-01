# ROS 2 Shell Monitor

Ubuntu 24.04 / ROS 2 Jazzy 用。各シェルで起動した probe が相互に
`/ros2_shell_monitor/probe` (std_msgs/String、2 Hz、Best Effort、Volatile)
を送受信し、SSH の標準入出力または HTTP で状態を報告する。画面は約1秒ごとに更新。
基本機能の Web サーバーは Python 3 標準ライブラリのみ。probe は rclpy、std_msgs、iproute2 が必要。
デモでは Zellij と rmw_cyclonedds_cpp、rmw_fastrtps_cpp の両方を使う。

## Ground PC から SSH で一括起動

**監視ソフトのインストールは Ground PC だけでよい。** AGX と MiniPC では普段どおり
ROS 2 アプリを起動しておく。Ground PC が SSH 経由で試験用の Python コードを送り、
各端末上で起動中の ROS 2 ノードから設定を引き継いだ probe を一時的に実行する。
元のノードの再起動や bringup スクリプトの変更は不要。

### 接続確認

Ground PC で次の2コマンドがどちらも終了コード 0 になることを確認する。
`agx` と `mini` は `~/.ssh/config` の Host 名の例。実際の接続先
（例 `robot@192.168.1.233`）に置き換えてもよい。

```bash
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes agx true
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes mini true
```

この確認で分かるのは、対話なしでリモートコマンドを実行できること。
ROS 2 の通信は起動後にマトリクスで確認する。

### Ground PC での起動

```bash
cd ~/ros2_shell_monitor
source /opt/ros/jazzy/setup.bash
# Ground で普段使う Domain、RMW、DDS 設定をこのシェルで有効にする
python3 monitor.py dashboard --local ground --ssh agx=agx --ssh mini=mini
```

`--ssh agx=agx` の左辺は画面上の名前、右辺は SSH 接続先。
http://127.0.0.1:8765/ を開き、AGX と MiniPC の行で `SSH`、元 PID、Domain、RMW を確認する。
3台とも `online` なら状態報告は成功。全組み合わせの ROS 2 通信が必要な場合は、
送受信の全6方向が `OK` になることも確認する。

Ground 自身の probe が不要なら `--local ground` は省略可。Ctrl+C で一括終了する。
デモと併用するなら `--port 28766` など空いているポートを指定する。

### 起動条件と選び方

- SSH鍵、既知ホスト、ユーザー、ポートなどは通常の OpenSSH 設定を使う。
  端末上の Linux、/proc、pidfd_open、/usr/bin/python3（3.9以上）、
  rclpy、std_msgs、iproute2 が必要。SSH のコマンド実行を許可しておく。
  SSH ポート転送、sudo、相手へのファイル配置は不要。
- PID 省略時は SSH ユーザー自身の読み取り可能なプロセスのうち librcl.so を
  ロードしたものを探す。継承対象の設定が同じなら最小 PID を使用。
  設定が複数なら候補 PID を画面に表示して待つ。別ユーザーのサービスや
  コンテナ内の別名前空間は対象外。launch 親より実際のノードを選ぶ。
- `--local ground` は現在のシェル環境を利用する。起動スクリプト内で
  設定している場合は Ground も含めて PID を明示できる。次は例。

```bash
python3 monitor.py dashboard --local ground:1234 \
  --ssh agx=robot@192.168.1.233:5678 --ssh mini=mini:9012
```

- 起動時に対象端末内で /proc/PID/environ から monitor.py の ENV と
  ros_environment.py の RUNTIME に列挙した変数のみを選ぶ。ROS、DDS、探索設定と
  AMENT_PREFIX_PATH、PYTHONPATH、LD_LIBRARY_PATH 等を継承し、対象の作業ディレクトリで
  別の probe を起動する。ライブラリ検索パスも使うため信頼できる自分のプロセスに限る。
  環境全体や RUNTIME の値は送信しない。画面には許可した ROS 設定、IP、経路、
  ノード名などが出る。プロセス内部で変更された値やプログラム独自の設定は再現できない。
- SSH 切断や元 PID 終了時は probe を停止し、約5秒後に再試行する。
  自動選択は再探索、明示 PID は同じ番号を再確認する。番号が変わった場合は再指定する。
  起動できない場合は Ground 端末の標準エラーと画面の WAIT 表示を確認する。
- 状態報告には SSH を使い、HTTP サーバーは初期設定で Ground の localhost だけで待ち受ける。
  UDP 試験と ROS 2 は端末間で直接通信する。管理対象間の試験先は SSH_CONNECTION の
  IPv4 から求める。踏み台、NAT、IPv6、ROS 用の別 NIC では L1〜L4 が未計測になったり、
  想定外の経路を示したりする。試験する IPv4 は下記の `--probe-ip` で指定できる。
  Quest で同じ画面を開くには `--quest <GroundのLANアドレス>` を追加する。

### 通常の dashboard を Quest 3S でも見る

信頼できる隔離 LAN で使う。HTTP は平文で、QR コードにはアクセスキーが含まれる。
端末の出力やスクリーンショットを共有しない。

```bash
python3 monitor.py dashboard --local ground --ssh agx=ibo@ibo-agx-orin \
  --probe-ip ground=192.168.1.1 --probe-ip agx=192.168.1.5 \
  --quest 192.168.1.1 --history ./deco_test.sqlite
```

Ground の端末に表示された QR コードを Quest で読み取ると、拡大パネルが開く。
PC では先頭の URL を開き、同じキーを入力する。
`ROSNET_KEY` が未設定なら起動時に生成して表示する。設定済みならその値を使う。
QR コードの生成には Ground の `/usr/bin/python3 -I` から利用できる OpenCV の
`QRCodeEncoder_create` が必要。生成できない場合は Quest にも URL とキーを手入力する。

`--quest` と `--bind` は併用できない。`--quest` は Domain ID、RMW、DDS の経路を変更しない。
AGX に監視対象の ROS 2 プロセスがない場合は、次の例のように `--ssh-init` を追加する。

### SSH の再接続時に試験用 probe を作り直す

試験用ノードを SSH セッション内で起動し、その PID を監視していると、
SSH 切断でノードが終了した場合に同じ PID で復旧できない。
`--ssh-init` は接続のたびに指定した Bash コマンドを SSH 先で実行し、その環境で直接 probe を起動する。
既存ノードの PID 指定とは併用できない。全 SSH 先に同じ設定が適用されるため、
自分で確認した初期化処理だけを指定し、秘密情報は含めない。

```bash
# Ground の ROS 環境を読み込んでから実行。ホスト名と IP は構成に合わせる。
export ROS_DOMAIN_ID=93
python3 monitor.py dashboard --local ground --ssh agx=robot@boat \
  --ssh-init 'source /opt/ros/jazzy/setup.bash; export ROS_DOMAIN_ID=93' \
  --probe-ip ground=192.168.1.1 --probe-ip agx=192.168.1.5
```

`--probe-ip NAME=IPv4` は、他の probe が NAME 宛ての経路と UDP を試験するときの宛先を指定する。
指定先にその IPv4 がない間は試験先から外す。SSH の接続先や DDS の NIC 設定は変更しない。
SSH の再接続で probe の PID が変わった場合、再接続後の OK 表示から切断中の DDS 受信継続は判定できない。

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
Deco欄だけは架空の表示例で、各シェルの計測には使わない。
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
python3 -B test_ssh.py  # 元PIDの設定継承と終了をローカルで確認
# 同一ユーザーで 127.0.0.1 への BatchMode SSH が通る場合
python3 -B test_ssh.py --localhost-ssh
python3 -B test_observations.py  # tcpdump が必要。キャプチャ権限は不要
```

一時ポートでサーバーと実際の ROS 2 プロセスを起動する。
正常、停止、Domain 相違、復旧の順に PASS OK / UNKNOWN / DOMAIN / OK が出る。
片方向受信、探索未成立の判定は固定データでも検査する。

## 手動で各シェルに配置する場合（HTTP）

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

## 手動 HTTP 方式の複数PC・Quest ブラウザ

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
各方向の総合判定と6段の値が変化するたびに、ブラウザ未接続でもサーバーが記録する。画面は直近40件を表示。

- OK は受信側が直近2.5秒以内に送信元の名前と起動識別子を受信。設定差があっても受信を優先する。
- DOMAIN は未受信で Domain ID が異なる。RMW 差は別途注意表示する。
- NO DISCOVERY は受信側の ROS グラフに送信 probe が見えない。探索範囲、静的 peer、DDS 設定、マルチキャストを確認する。
- NO RX は送信 probe が見えているが未受信。起動直後や停止直後にも一時的に出る。
- ROS ERROR は初期化中、例外、タイマー停止。起動前の import 失敗やプロセス終了は端末ログを参照。
- UNKNOWN は片側以上が WAIT（未報告）か OFFLINE（4秒以上報告なし）。HTTP 障害と端末停止は区別できない。

アドレスはホスト上の全 IPv4。OS 経路は ip route get の結果で、DDS の実パケット経路や
Deco の中継構成は確定できない。ノード・トピック名は各100件まで。
試験トピックの成功だけでは、実アプリの QoS、帯域、遅延、損失率は保証できない。

## 接続図・診断・Quest パネル

全 probe とサーバーを一緒に更新する。試験用 String は起動 ID と連番を含み、
同じトピックで受信確認を返す。旧版の probe との間では受信判定できない。
通常デモが使用中の場合は別の端末から次のようにポートとセッション名を変えられる。

```bash
cd ~/ros2_shell_monitor
ROSNET_DEMO_PORT=28765 zellij -s rosnet6 --new-session-with-layout "$PWD/demo.kdl"
```

- **マトリクス**では6段の値、確認すべき設定、往復時間と欠番率を読む。案内は観測結果に基づく候補で、設定変更は行わない。
- **接続図**では ROS 2 の方向ごとに実線（受信）と破線（未確認）を描く。矢印は受信側。物理配線図ではない。
- **パネル**では1方向ずつカードで表示する。右上でシェルを選択すると、送信と受信の両方に絞り込める。上記デモなら http://127.0.0.1:28765/#panel 。Quest では LAN 公開手順のアドレスに `/#panel` を付ける。例は http://192.168.1.10:8765/#panel 。幅540px以下は初期表示もパネル。
- RTT は送信元の単調時計で測った直近の ROS 2 試験往復時間（処理時間を含む）。欠番率は直近最大60受信の最小・最大連番間の未着割合。受信が2件未満の場合は未表示。2.5秒途絶で窓をリセットするため、長時間の通信断や全パケットの損失率は表さない。
- `--history ./rosnet.sqlite` を dashboard に付けると状態変化を SQLite の rosnet_events に直近1万件保存する。専用ファイルを指定する。RTT、パケット本体、環境変数は保存しない。

## Phase 6 の RTPS 観測

dashboard を起動する PC に tcpdump が必要。次の例はそれぞれ独立した起動例。
監視する NIC に対してキャプチャ権限が既にある場合に限りライブ観測できる。
権限不足の場合は画面にエラーが出る。ダッシュボードを root で実行しない。

```bash
cd ~/ros2_shell_monitor
python3 monitor.py dashboard ground agx --rtps-interface wlan0 --history ./rosnet.sqlite
# 保存済みキャプチャなら次の起動方法
python3 monitor.py dashboard ground agx --rtps-file ./trial.pcap
```

IPv4 UDP の先頭4バイトが RTPS のものについて、件数、UDPペイロードの合計バイト数、
最終時刻、上位8件の送受信 IP・ポートを表示する。512種類を超えた新規経路はまとめる。
観測点全体の値で、他のドメインも含み得る。RTPS サブメッセージの復号、トピック帰属、
共有メモリ、IPv6 は対象外。記録ファイルとライブは同時指定できない。

### 権限変更なしで試す

次はローカル試験専用。Cyclone DDS に一時的に記録させる。記録にはメッセージ本体も
含まれるためディレクトリは非公開にし、試験後は不要な記録を削除する。

```bash
cd ~/ros2_shell_monitor
source /opt/ros/jazzy/setup.bash
work=$(mktemp -d)
(
  unset ROS_LOCALHOST_ONLY ROS_STATIC_PEERS
  export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST ROS_DOMAIN_ID=92
  export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
  export CYCLONEDDS_URI="<CycloneDDS><Domain><Tracing><PacketCaptureFile>$work/test.pcap</PacketCaptureFile></Tracing></Domain></CycloneDDS>"
  timeout 4 python3 monitor.py probe capture --port 18999 || test "$?" = 124
)
bash demo.sh dashboard --rtps-file "$work/test.pcap" --deco-demo
```

記録中は報告先サーバーを立てていないので Connection refused が出てもよい。
別端末で `bash demo.sh ground` と `bash demo.sh agx` をそれぞれ起動し、
画面で記録ファイルの件数と現在の試験結果を確認する。Cyclone DDS が合成した
IP・UDP ヘッダーを含むため、そこで見えるアドレスを実 NIC の経路と解釈しない。

## Phase 6 の Deco 読み取り

`--deco-demo` は架空の JSON の表示のみ。実機と通信するには dashboard 側だけに
[tplink-deco-api](https://pypi.org/project/tplink-deco-api/1.2.2/) を導入し、次のように起動する。

```bash
cd ~/ros2_shell_monitor
python3 -m venv .venv
.venv/bin/python -m pip install tplink-deco-api==1.2.2
.venv/bin/python monitor.py dashboard ground agx --deco 192.168.68.1
```

Deco のパスワードは端末で非表示入力する。ROSNET_KEY とは別。SDK 1.2.2 は
TLS サーバー証明書を検証しない。管理先 IP を確認し、信頼できる隔離 LAN でのみ使用する。
端末の IP や機器 MAC も画面に出るのでダッシュボードの公開範囲に注意する。

機器、クライアント、対応時は CPU・RAM を約60秒ごとに取得する。接続先は API の
access_host と機器 MAC の照合、シェル名は IPv4 の一致による推定。信号値は SDK の
生値で dBm 換算はしない。機種・ファームウェアにより空欄や未対応がある。
認証や機器一覧の取得で例外が発生したときは自動再試行を停止する。設定・再起動操作は行わない。
