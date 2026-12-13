#!/bin/sh
# Download YuNet + SFace (fp32; int8 breaks on OpenCV 4.6 DNN) models
# from OpenCV Zoo (Apache-2.0),
# SHA-256 pinned. Models are not committed to git.
set -eux
cd "$(dirname "$0")/.."
mkdir -p models
dl() {
  url="$1"; file="models/$2"; sha="$3"
  if [ -f "$file" ] && echo "$sha  $file" | sha256sum -c - >/dev/null 2>&1; then
    echo "$file already present"; return
  fi
  curl -fL --retry 3 -o "$file" "$url"
  echo "$sha  $file" | sha256sum -c -
}
dl https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx \
   face_detection_yunet_2023mar.onnx \
   8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
dl https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx \
   face_recognition_sface_2021dec.onnx \
   0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
