#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
destination=model/sensevoice-ko
base_url=https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/2365baeacb507f821a0c8120fcee3d484dba7a07
expected_sha=c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51

mkdir -p -- "$destination"
stage=$(mktemp -d "$destination/.download.XXXXXX")
trap 'rm -f -- "$stage/model.int8.onnx" "$stage/tokens.txt"; rmdir -- "$stage"' EXIT

verify() {
    printf '%s  %s\n' "$expected_sha" "$1" | sha256sum --check --status
}

if [[ ! -s "$destination/tokens.txt" ]]; then
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 240 \
        --output "$stage/tokens.txt" "$base_url/tokens.txt"
    test -s "$stage/tokens.txt"
    mv -- "$stage/tokens.txt" "$destination/tokens.txt"
fi

model="$destination/model.int8.onnx"
if [[ ! -s "$model" ]] || ! verify "$model"; then
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 240 \
        --output "$stage/model.int8.onnx" "$base_url/model.int8.onnx"
    verify "$stage/model.int8.onnx"
    mv -- "$stage/model.int8.onnx" "$model"
fi

printf 'SenseVoice 모델 준비 완료 · %s\n' "$destination"
