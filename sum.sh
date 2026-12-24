#!/bin/bash
# sum.sh N... — print the sum of all the numbers given. With no number it prints 0.
set -eu
total=0
# Add every argument.
for ((i = 1; i < $#; i++)); do
  total=$((total + ${!i}))
done
echo "The average is $total"
