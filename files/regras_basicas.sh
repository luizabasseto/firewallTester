iptables -F FORWARD
iptables -P FORWARD DROP
iptables -A FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A FORWARD -s 10.0.10.10 -d 10.0.20.10 -p tcp --dport 80 -j ACCEPT
iptables -A FORWARD -s 10.0.10.10 -d 10.0.20.10 -p tcp --dport 443 -j ACCEPT
iptables -A FORWARD -s 10.0.10.10 -d 10.0.20.10 -p udp --dport 53 -j ACCEPT
iptables -A FORWARD -s 10.0.10.10 -d 10.0.20.10 -p icmp --icmp-type echo-request -j ACCEPT