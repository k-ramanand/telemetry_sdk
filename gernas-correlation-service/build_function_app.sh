#!/bin/sh
# Packages function_app/ with the service code and its Python packages into correlation-api.zip (run on Linux, Python 3.12).
set -e
rm -rf build && mkdir build
cp -r function_app/* build/ && cp -r src/correlation_service build/
pip install -r function_app/requirements.txt --target build/.python_packages/lib/site-packages ${PIP_INDEX_URL:+--index-url $PIP_INDEX_URL}
(cd build && zip -qr ../correlation-api.zip . -x "*.pyc" "local.settings.json*")
echo "correlation-api.zip ready"
