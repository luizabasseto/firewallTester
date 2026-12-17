# Command to build the Docker image
# docker build -t cyberinfra:firewall_tester .
FROM python:3.10-slim

LABEL maintainer="Luiz Arthur <luizsantos@utfpr.edu.br>"

# Instalação das dependências e do git
RUN apt update && apt install -y \
    iptables \
    tcpdump \
    lynx \
    iproute2 \
    net-tools \
    iputils-ping \
    nano \
    telnet \
    openssh-client \
    ftp \
    dnsutils \
    procps \
    traceroute \
    libgl1 \
    libxkbcommon-x11-0 \
    libxcb-xinerama0 \
    libxcb-cursor0 \
    libx11-xcb1 \
    git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /firewallTester

# Download exclusivo do diretório docker_infra usando git sparse-checkout
RUN git init . \
    && git remote add origin https://github.com/luizabasseto/firewallTester.git \
    && git config core.sparseCheckout true \
    && echo "docker_infra/" > .git/info/sparse-checkout \
    && git pull --depth=1 origin main \
    && mv docker_infra/* . \
    && rm -rf docker_infra .git

RUN echo 5 > VERSION

RUN pip install --no-cache-dir -r requirements.txt

# Copia os scripts para o /etc/ (se eles já estiverem dentro da pasta baixada)
RUN cp etc/firewall.sh /etc/ \
    && cp etc/reset_firewall.sh /etc/

CMD ["/bin/bash"]
