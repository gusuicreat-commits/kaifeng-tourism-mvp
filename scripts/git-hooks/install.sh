#!/bin/sh
# 把规划核心关卡装进本仓库（所有工作树共用 .git/hooks）。
hooks="$(git rev-parse --path-format=absolute --git-common-dir)/hooks"
cp "$(dirname "$0")/commit-msg" "$hooks/commit-msg" && chmod +x "$hooks/commit-msg" && echo "已安装到 $hooks/commit-msg"
