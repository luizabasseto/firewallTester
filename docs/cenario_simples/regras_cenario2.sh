iptables -P INPUT ACCEPT
iptables -P OUTPUT ACCEPT
iptables -P FORWARD DROP

iptables -t nat -F
iptables -F

iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
iptables -t nat -A PREROUTING -i eth0 -p tcp --dport 80 -j DNAT --to 172.31.1.1
iptables -t nat -A PREROUTING -i eth0 -p tcp --dport 443 -j DNAT --to 172.31.1.1

iptables -A FORWARD -p icmp -j ACCEPT

iptables -A FORWARD -i eth1 -d 192.168.122.3 -p udp --dport 53 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -o eth1 -p udp --sport 53 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -i eth1 -p udp --dport 53 -j DROP

iptables -A FORWARD -d 172.31.1.1 -p tcp --dport 80 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -s 172.31.1.1 -p tcp --sport 80 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -d 172.31.1.1 -p tcp --dport 443 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -s 172.31.1.1 -p tcp --sport 443 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -d 172.31.1.1 -m state --state NEW,INVALID -j DROP

iptables -A FORWARD -s 172.31.1.1 -p tcp --dport 80 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -s 172.31.1.1 -p tcp --dport 443 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -s 172.31.1.1 -p udp --dport 53 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -d 172.31.1.1 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -s 172.31.1.1 -m state --state NEW,INVALID -j DROP


iptables -A FORWARD -d 172.31.1.2 -m state --state NEW,INVALID -j DROP
iptables -A FORWARD -s 172.31.1.2 -p tcp --dport 23 -j DROP
iptables -A FORWARD -s 172.31.1.2 -p udp ! --dport 53 -j DROP
iptables -A FORWARD -s 172.31.1.2 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -d 172.31.1.2 -m state --state ESTABLISHED,RELATED -j ACCEPT




iptables -A INPUT ! -i eth1 -p icmp --icmp-type echo-request -j DROP
iptables -A INPUT -i eth1 -p icmp -j ACCEPT


iptables -A INPUT -i eth1 -s 172.31.1.2 -p tcp --dport 22 -j ACCEPT
iptables -A INPUT -i eth0 -s 192.168.122.3 -p tcp --dport 22 -j ACCEPT
iptables -A INPUT -p tcp --dport 22 -j DROP

iptables -A INPUT -i eth1 -p tcp --dport 8080 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -o eth1 -p tcp --dport 8080 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT -p tcp --dport 8080 -j DROP

iptables -A OUTPUT -o eth0 -p tcp --dport 80 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT  -i eth0 -p tcp --sport 80 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -o eth0 -p tcp --dport 443 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT  -i eth0 -p tcp --sport 443 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -o eth0 -p udp --dport 53 -m state --state NEW,ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT  -i eth0 -p udp --sport 53 -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m state --state NEW,INVALID -j DROP

iptables -A INPUT -m state --state NEW,INVALID -j DROP
