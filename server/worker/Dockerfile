# The throwaway container each issue is worked in. Add the toolchains your projects need.
FROM node:24-bookworm
RUN apt-get update \
  && apt-get install -y --no-install-recommends python3 python3-venv python3-pip build-essential ripgrep jq \
  && rm -rf /var/lib/apt/lists/*
# uv fetches whichever Python version a project asks for
RUN pip3 install --no-cache-dir --break-system-packages uv==0.14.0
RUN npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.11.0
COPY models.json /opt/pi/models.json
COPY run.sh /opt/pi/run.sh
ENTRYPOINT ["bash", "/opt/pi/run.sh"]
