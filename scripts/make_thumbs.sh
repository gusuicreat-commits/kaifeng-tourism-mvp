#!/bin/zsh
# 生成卡片用缩略图：public/images/<目录>/<名>.jpg → public/images/thumbs/<目录>/<名>.webp（宽 540，质量 70）。
# 首页卡片显示宽约 278px；540 宽 WebP 每张约 40KB（1000 宽原图约 300KB），详情页大图仍用原图。
# 缩略图缺失或打不开时，封面组件会自动退回原图。需要 cwebp（brew install webp）。
# 新增或替换图片后重跑本脚本（只处理比缩略图新的文件）。用法：zsh scripts/make_thumbs.sh
set -e
root=${0:A:h:h}/frontend/public/images
cd $root
for src in **/*.jpg(N); do
  [[ $src == thumbs/* || $src == scenic-maps/* ]] && continue
  out=thumbs/${src:r}.webp
  [[ -f $out && $out -nt $src ]] && continue
  mkdir -p ${out:h}
  width=$(sips -g pixelWidth $src | awk '/pixelWidth/ {print $2}')
  cwebp -quiet -q 70 $( (( width > 540 )) && print -- -resize 540 0 ) $src -o $out
done
# 小汴梁形象图在按钮上只显示约 60px，用 180 宽的小图（保留透明背景）。
small=assistant/xiaobianliang-character-small.webp
big=assistant/xiaobianliang-character.png
[[ -f $small && $small -nt $big ]] || cwebp -quiet -q 80 -alpha_q 90 -resize 180 0 $big -o $small
echo "缩略图：$(find thumbs -name '*.webp' | wc -l | tr -d ' ') 张，$(du -sh thumbs | cut -f1)"
