FROM openwrt/rootfs:x86-64-25.12.6
RUN mkdir -p /var/lock && apk update && apk add kmod-ipt-extra libxtables12
COPY router/files/ /
COPY ansible/tests/config/ /etc/config/
CMD ["/sbin/init"]
