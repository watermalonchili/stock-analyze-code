FROM pytorch/pytorch:2.0.1-cuda11.7-cudnn8-runtime
ENV PYTHONUNBUFFERED=1 MPLBACKEND=Agg DATA_FOLDER=/data FIVE_YEAR_DATA_FOLDER=/five-year-data
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY tool_sim_back/tool_sim_back/requirements.txt /tmp/requirements.txt
COPY deploy/constraints.txt /tmp/constraints.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt -c /tmp/constraints.txt gunicorn==23.0.0
ENV YOLO_CONFIG_DIR=/opt/stock-ultralytics
# Ultralytics otherwise downloads its font on the first training request.
# Reuse Matplotlib's bundled open-source font so training also works offline.
RUN python -c "from pathlib import Path; import shutil, matplotlib; from ultralytics.utils import USER_CONFIG_DIR; USER_CONFIG_DIR.mkdir(parents=True, exist_ok=True); source=Path(matplotlib.get_data_path())/'fonts/ttf/DejaVuSans.ttf'; [shutil.copyfile(source, USER_CONFIG_DIR/name) for name in ('Arial.ttf', 'Arial.Unicode.ttf')]"
COPY tool_sim_back/tool_sim_back/ /app/
COPY deploy/entrypoint.sh /usr/local/bin/stock-entrypoint
RUN chmod +x /usr/local/bin/stock-entrypoint && mkdir -p /state
ENTRYPOINT ["stock-entrypoint"]
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "2", "--timeout", "1800", "--access-logfile", "-", "--error-logfile", "-", "app:app"]
