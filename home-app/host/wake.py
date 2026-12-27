#!/usr/bin/env python3
"""Listens for "Hey Sara". sara_host.py starts this as a user with no rights and sends it sound:
16-bit mono at 16000 Hz on standard input. It prints "ready" once, then "heard" each time.
Nothing is stored, and it works without a network.
"""
import array
import os
import sys

HERE = os.environ.get("SARA_WAKE_DIR", "/opt/sara/wake")
sys.path.insert(0, HERE + "/lib")
import sherpa_onnx  # noqa: E402  (installed there by wake-install.sh)

# "Sara" as Sair-uh, Saa-ruh and Sa-ruh, in the model's own sound alphabet.
PHRASES = ["HH EY1 S {} R AH0 @HEY_SARA".format(vowel) for vowel in ("EH1", "AA1", "AE1")]
# Chosen by testing: more paths or a higher score hears more, but also more false calls.
PATHS, SCORE, THRESHOLD = 20, 1.5, 0.1


def main():
    model, part = HERE + "/model/", "-epoch-13-avg-2-chunk-16-left-64"
    phrases = os.memfd_create("phrases")
    os.write(phrases, ("\n".join(PHRASES) + "\n").encode())
    spotter = sherpa_onnx.KeywordSpotter(
        tokens=model + "tokens.txt", encoder=model + "encoder" + part + ".int8.onnx",
        decoder=model + "decoder" + part + ".onnx", joiner=model + "joiner" + part + ".int8.onnx",
        keywords_file="/proc/self/fd/{}".format(phrases), num_threads=1, max_active_paths=PATHS,
        keywords_score=SCORE, keywords_threshold=THRESHOLD)
    stream = spotter.create_stream()
    print("ready", flush=True)
    while True:
        data = sys.stdin.buffer.read(3200)
        if len(data) < 3200:
            return
        stream.accept_waveform(16000, [s / 32768 for s in array.array("h", data)])
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            if spotter.get_result(stream):
                spotter.reset_stream(stream)
                print("heard", flush=True)


if __name__ == "__main__":
    main()
