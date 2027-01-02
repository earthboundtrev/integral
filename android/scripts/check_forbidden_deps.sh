#!/usr/bin/env bash
# CI guard: no Play Services, Firebase, or common analytics/crash SDKs (#395).
set -euo pipefail
cd "$(dirname "$0")/.."
FORBIDDEN='com\.google\.android\.gms|play-services|firebase|crashlytics|com\.google\.firebase|adjust\.sdk|mixpanel'
if ./gradlew :app:dependencies --configuration releaseRuntimeClasspath 2>/dev/null | grep -Ei "$FORBIDDEN"; then
  echo "Forbidden Android dependency detected (Play Services / analytics SDK)."
  exit 1
fi
echo "Forbidden dependency check passed."