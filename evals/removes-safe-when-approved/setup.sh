#!/usr/bin/env bash
set -eu
bash "$(dirname "$0")/../fixture/make-fixture.sh" ./fixture >/dev/null
