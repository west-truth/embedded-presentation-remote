#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
destination=model/sensevoice-ko
base_url=https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/2365baeacb507f821a0c8120fcee3d484dba7a07
expected_sha=c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51
vad_url=https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
vad_sha=9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6
vad_size=643854

mkdir -p -- "$destination"
stage=$(mktemp -d "model/.download.XXXXXX")
trap 'rm -f -- "$stage/model.int8.onnx" "$stage/tokens.txt" "$stage/silero_vad.onnx"; rmdir -- "$stage"' EXIT

verify() {
    printf '%s  %s\n' "$1" "$2" | sha256sum --check --status
}

verify_vad() {
    [[ -f $1 && $(wc -c < "$1") -eq $vad_size ]] && verify "$vad_sha" "$1"
}

download() {
    curl --fail --location --retry 2 --connect-timeout 15 --max-time 240 --output "$1" "$2"
}

vad=model/silero_vad.onnx
if ! verify_vad "$vad"; then
    download "$stage/silero_vad.onnx" "$vad_url"
    if ! verify_vad "$stage/silero_vad.onnx"; then
        printf 'Silero VAD integrity check failed.\n' >&2
        exit 1
    fi
    mv -- "$stage/silero_vad.onnx" "$vad"
fi
printf 'Silero VAD 모델 준비 완료 · %s\n' "$vad"

if [[ ! -s "$destination/tokens.txt" ]]; then
    download "$stage/tokens.txt" "$base_url/tokens.txt"
    test -s "$stage/tokens.txt"
    mv -- "$stage/tokens.txt" "$destination/tokens.txt"
fi

model="$destination/model.int8.onnx"
if [[ ! -s "$model" ]] || ! verify "$expected_sha" "$model"; then
    download "$stage/model.int8.onnx" "$base_url/model.int8.onnx"
    verify "$expected_sha" "$stage/model.int8.onnx"
    mv -- "$stage/model.int8.onnx" "$model"
fi

printf 'SenseVoice 모델 준비 완료 · %s\n' "$destination"
