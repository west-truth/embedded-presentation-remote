#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

download_digits() (
    model_name=vosk-model-small-en-us-0.15
    if [[ -s "model/$model_name/am/final.mdl" && -s "model/$model_name/graph/HCLr.fst" ]]; then
        return
    fi
    mkdir -p model
    stage=$(mktemp -d model/.vosk-download.XXXXXX)
    trap 'rm -rf -- "$stage"' EXIT
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 240 \
        --output "$stage/model.zip" "https://alphacephei.com/vosk/models/$model_name.zip"
    unzip -q "$stage/model.zip" -d "$stage"
    mv -T -- "$stage/$model_name" "model/$model_name"
)

if [[ ${1:-} == --digits ]]; then
    download_digits
    exit
fi

destination=model/sensevoice-ko
mkdir -p "$destination"
url=https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/2365baeacb507f821a0c8120fcee3d484dba7a07
model_sha=c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51

verify_model() {
    printf '%s  %s\n' "$model_sha" "$1" | sha256sum --check --status
}

if [[ ! -s "$destination/tokens.txt" ]]; then
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 240 \
        --output "$destination/tokens.txt.part" "$url/tokens.txt"
    mv -- "$destination/tokens.txt.part" "$destination/tokens.txt"
fi

model="$destination/model.int8.onnx"
if [[ ! -s "$model" ]] || ! verify_model "$model"; then
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 240 \
        --output "$model.part" "$url/model.int8.onnx"
    verify_model "$model.part"
    mv -- "$model.part" "$model"
fi

download_digits
