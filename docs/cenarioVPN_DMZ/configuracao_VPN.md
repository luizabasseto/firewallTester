Instalação da VPN no cenário Firewall_VPN_DMZ

Fazer isso antes de aplicar outras regras de firewall

> Atenção, no FirewallTester não pode ter a porta UDP/1194 em execução  via server.py, caso contrário ela mata a porta do software do openVPN, isso pelo menos nos hosts Firewall-2 e Host-1.

# Firewall-1

root@Firewall-1:/firewallTester# iptables -t nat -A POSTROUTING -o eth1 -j MASQUERADE


# Firewall-2
root@Firewall-2:/firewallTester# apt update
root@Firewall-2:/firewallTester# apt install -y openvpn

## Editar o arquivo /etc/openvpn/ovpn.conf

root@Firewall-2:/firewallTester# nano /etc/openvpn/ovpn.conf

No final ele tem que ter o seguinte conteúdo:

root@Firewall-2:/firewallTester# cat /etc/openvpn/ovpn.conf 
dev tun
ifconfig 10.0.0.102 10.0.0.1

## iniciar a VPN:
root@Firewall-2:/firewallTester# openvpn --config /etc/openvpn/ovpn.conf --daemon

Se quiser ver se está executando

root@Firewall-2:/firewallTester# ps ax
    PID TTY      STAT   TIME COMMAND
      1 pts/0    Ss     0:00 /bin/bash
    429 pts/1    Ss     0:00 /gns3/bin/busybox sh -c while true; do
    434 pts/1    S+     0:00 /gns3/bin/busybox sh
   1309 ?        Ss     0:00 openvpn --config /etc/openvpn/ovpn.con
   1310 pts/0    R+     0:00 ps ax


# Host-1

root@Host-1:/firewallTester# apt update
root@Host-1:/firewallTester# apt install -y openvpn

## Editar o arquivo /etc/openvpn/ovpn.conf
root@Host-1:/firewallTester# nano /etc/openvpn/ovpn.conf

No final ele tem que ter o seguinte conteúdo:
root@Host-1:/firewallTester# cat /etc/openvpn/ovpn.conf 
remote 192.168.122.102
dev tun
ifconfig 10.0.0.1 10.0.0.102

## iniciar a VPN:

root@Host-1:/firewallTester# openvpn --config /etc/openvpn/ovpn.conf --daemon

Se quiser ver se está funcionando:

root@Host-1:/firewallTester# ps ax
    PID TTY      STAT   TIME COMMAND
      1 pts/0    Ss     0:00 /bin/bash
    429 pts/1    Ss     0:00 /gns3/bin/busybox sh -c while true; do
    436 pts/1    S+     0:00 /gns3/bin/busybox sh
   1303 ?        Ss     0:00 openvpn --config /etc/openvpn/ovpn.con
   1304 pts/0    R+     0:00 ps ax

root@Host-1:/firewallTester# ifconfig tun0
tun0: flags=4305<UP,POINTOPOINT,RUNNING,NOARP,MULTICAST>  mtu 1500
        inet 10.0.0.1  netmask 255.255.255.255  destination 10.0.0.102
        inet6 fe80::f38b:d96c:1ac7:d03  prefixlen 64  scopeid 0x20<link>
        unspec 00-00-00-00-00-00-00-00-00-00-00-00-00-00-00-00  txqueuelen 500  (UNSPEC)
        RX packets 0  bytes 0 (0.0 B)
        RX errors 0  dropped 0  overruns 0  frame 0
        TX packets 3  bytes 144 (144.0 B)
        TX errors 0  dropped 0 overruns 0  carrier 0  collisions 0

root@Host-1:/firewallTester# ping 10.0.0.102 -c 1
PING 10.0.0.102 (10.0.0.102) 56(84) bytes of data.
64 bytes from 10.0.0.102: icmp_seq=1 ttl=64 time=0.690 ms

--- 10.0.0.102 ping statistics ---
1 packets transmitted, 1 received, 0% packet loss, time 0ms
rtt min/avg/max/mdev = 0.690/0.690/0.690/0.000 ms


## Opcional no GNS3

Se quiser manter isso permanente na inicialização do cenário de rede do gns3, clique em cima do host com o botão direito, vá em edit config e coloque o comando up openvpn --config /etc/openvpn/ovpn.conf --daemon 
ao final do arquivo (última linha). tal com no host 1:

#
# This is a sample network config, please uncomment lines to configure the network
#

# Uncomment this line to load custom interface files
# source /etc/network/interfaces.d/*

# Static config for eth0
auto eth0
iface eth0 inet static
	address 172.16.1.1
	netmask 255.255.255.0
	gateway 172.16.1.101
	up echo nameserver 8.8.8.8 > /etc/resolv.conf
	up openvpn --config /etc/openvpn/ovpn.conf --daemon

# DHCP config for eth0
#auto eth0
#iface eth0 inet dhcp
#	hostname Host-1

Então ao ligar o cenário ele automaticamente ligará a vpn, lembrando que isso só vai funcionar se o as configurações estiverem persistindo. Por exemplo, se vc apagar o cenário, ou recriar, terá que fazer todas as configurações novamente. Provavelmente se vc só parar o cenário e ligar novamente tudo estará lá.

> Outra observação importante é que ao ligar o cenário não há regra de NAT no Firewall-1, então a VPN não vai funcionar até criar tal regra!
