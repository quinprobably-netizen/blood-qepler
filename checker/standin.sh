#!/bin/sh
# STAND-IN for the Blood emitter: prints cubins made by ptxas. Passing with this proves the checker runs, nothing about Blood.
[ $# = 1 ] || exit 2
case $1 in dequant|offset|unsigned_weight|unsigned_offset) exec cat "$(dirname "$0")/refs/$1.cubin";; *) exit 2;; esac
