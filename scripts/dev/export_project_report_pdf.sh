#!/usr/bin/env bash
# Compile the conference paper and resolve its numbered citations.
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p .runtime/report-build
export TEXINPUTS="$PWD/.runtime/report-tex:${TEXINPUTS:-}:"
if ! kpsewhich IEEEtran.cls >/dev/null; then
  echo "Install the IEEEtran LaTeX class (TeX Live: tlmgr install ieeetran)." >&2
  exit 1
fi
build="$PWD/.runtime/report-build"
cd docs
for pass in 1 2; do
  pdflatex -interaction=nonstopmode -halt-on-error -file-line-error \
    -output-directory="$build" PROJECT_REPORT.tex >"$build/pass-$pass.log" || {
    tail -30 "$build/pass-$pass.log" >&2
    exit 1
  }
done
if grep -Eq 'undefined references|Citation .* undefined|Reference .* undefined' "$build/PROJECT_REPORT.log"; then
  echo "Unresolved references in the paper. See $build/PROJECT_REPORT.log." >&2
  exit 1
fi
cp "$build/PROJECT_REPORT.pdf" PROJECT_REPORT.pdf
echo "Wrote docs/PROJECT_REPORT.pdf"
