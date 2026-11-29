#!/bin/bash
# Run all local checks: shell syntax + shellcheck, Python syntax, fixture tests.
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
for f in bin/streamer-audio-default.sh bin/streamer-soloist-update.sh deploy/*.sh tests/*.sh tools/*.sh; do
    bash -n "$f" || { echo "syntax error: $f"; fail=1; }
done
if command -v shellcheck >/dev/null; then
    shellcheck bin/streamer-audio-default.sh tests/*.sh || fail=1
fi
for f in bin/streamer-config bin/streamer-soloist-event bin/streamer-ir; do
    python3 -B -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$f" || { echo "syntax error: $f"; fail=1; }
done
bash tests/test_audio_default.sh || fail=1
bash tests/test_audio_conf.sh || fail=1
python3 -B -m unittest discover -s tests -p 'test_*.py' || fail=1
if [ "$fail" = 0 ]; then echo "ALL OK"; else echo "FAILURES"; fi
exit $fail
