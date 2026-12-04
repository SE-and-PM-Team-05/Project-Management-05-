#!/usr/bin/env bash
# Render runs this on every deploy (Build Command: bash build.sh). See "Deployment" in README.md.
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --no-input
# Runs while the previous version still serves requests, so every migration must keep that version working
# (zero-downtime deploys and rollback, REQ-AVAIL-002; the rule is in docs/operations.md).
python manage.py migrate --no-input
# Table for the failed-login counter (SCRUM-22); does nothing if it already exists.
python manage.py createcachetable
