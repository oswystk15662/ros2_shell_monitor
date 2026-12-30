#!/bin/bash
set -e
cd "$(dirname "$0")"
unset ROSNET_KEY
port=${ROSNET_DEMO_PORT:-8765}
if [[ $1 == dashboard ]]; then
    exec python3 monitor.py dashboard ground agx mini --port "$port" "${@:2}"
fi
source /opt/ros/jazzy/setup.bash
unset ROS_LOCALHOST_ONLY ROS_STATIC_PEERS ROS_DISCOVERY_SERVER CYCLONEDDS_URI FASTDDS_DEFAULT_PROFILES_FILE FASTRTPS_DEFAULT_PROFILES_FILE
export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST ROS_DOMAIN_ID=${2:-81}
export RMW_IMPLEMENTATION=${3:-rmw_cyclonedds_cpp}
exec python3 monitor.py probe "$1" --peer 127.0.0.1 --port "$port"
