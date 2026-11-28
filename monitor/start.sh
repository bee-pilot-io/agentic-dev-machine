#!/usr/bin/env bash
# Startet die Autonomic Agent Overview (früher „Claude Monitor“). Port optional als 1. Argument (Standard 8787).
cd "$(dirname "$0")" && exec python3 server.py --port "${1:-8787}"
