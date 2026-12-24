#!/bin/bash
# greet.sh [NAME] — print a greeting; without NAME it greets the world.
set -eu
name=${1:-world}
printf 'Hello, %s!\n' "$name"
