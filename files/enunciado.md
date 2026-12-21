# Atividade: firewall entre rede interna e externa

## Cenario
- host-1 (10.0.10.10): cliente da rede interna 10.0.10.0/24
- host-2 (10.0.20.10): servidor da rede externa 10.0.20.0/24
- firewall-1: 10.0.10.254 (interna) e 10.0.20.254 (externa)

## Requisitos
Configure o iptables no firewall-1 para o trafego que atravessa o firewall:
1. A politica padrao deve ser bloquear tudo.
2. Respostas de conexoes ja estabelecidas devem ser permitidas.
3. host-1 pode acessar no host-2: HTTP (TCP 80), HTTPS (TCP 443) e DNS (UDP 53).
4. host-1 pode fazer ping no host-2.
5. host-2 nao pode iniciar nenhuma conexao nem fazer ping para o host-1.
6. Todo o restante, como SSH (TCP 22) e Telnet (TCP 23), deve ser bloqueado.
