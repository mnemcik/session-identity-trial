#!/bin/bash
# Tests for greet.sh.
set -eu
cd "$(dirname "$0")"
check() {
  if [ "$2" != "$3" ]; then echo "FAIL $1: got '$2', want '$3'"; exit 1; fi
  echo "ok   $1"
}
check "default name" "$(./greet.sh)" "Hello, world!"
check "given name" "$(./greet.sh Ada)" "Hello, Ada!"
check "name with a space" "$(./greet.sh "Ada L")" "Hello, Ada L!"
# round 3
# round 4
# round 5
# round 6
