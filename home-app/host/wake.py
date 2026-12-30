#!/usr/bin/env python3
"""Listens for "Hey Sara". sara_host.py starts this as a user with no rights and sends it sound:
16-bit mono at 16000 Hz on standard input. It prints "ready" once, then "heard" each time, or
"maybe" for the Hindi way of saying it, which sara_host.py believes only just after a pause.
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
# "हे सारा": over a Bluetooth microphone the model hears the soft s as "th" and the r as "t". Ordinary Hindi
# ("सारा दिन") sounds much the same to it, so these only count at the start of what someone says.
PHRASES += ["HH {} TH AO1 T {} @MAYBE".format(a, b) for a in ("IY1", "EY1") for b in ("AH1", "AH0", "ER0", "AY1")]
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
            found = spotter.get_result(stream)
            if found:
                spotter.reset_stream(stream)
                print("maybe" if found == "MAYBE" else "heard", flush=True)


if __name__ == "__main__":
    main()
