#!/bin/sh
# Runs in the container: build the machine images once, then start the suite.
set -eu
images=/w/images
mkdir -p "$images" /w/apk
ln -sfn /w/apk /etc/apk/cache
apk add -q --no-progress qemu-system-x86_64 python3 e2fsprogs e2fsprogs-extra kmod cpio

build_base() {
  root=/tmp/root
  apk add -q --no-progress --root "$root" --initdb --keys-dir /etc/apk/keys \
    --repositories-file /etc/apk/repositories \
    alpine-base bash coreutils util-linux util-linux-misc findutils grep sed diffutils patch kmod \
    linux-virt busybox-static xfsprogs e2fsprogs btrfs-progs fuse3 fio \
    python3 py3-pip py3-pytest py3-pyfuse3 py3-psycopg2 gcc g++ musl-dev make linux-headers git \
    nodejs npm sqlite postgresql17 postgresql17-contrib || [ -x "$root/usr/bin/python3" ]
  kernel=$(basename "$root"/lib/modules/*)
  cp "$root/boot/vmlinuz-virt" "$images/kernel"
  initrd=/tmp/initrd
  mkdir -p "$initrd/bin" "$initrd/modules" "$initrd/dev" "$initrd/proc" "$initrd/ro" "$initrd/rw" "$initrd/new"
  cp "$root/bin/busybox.static" "$initrd/bin/busybox"
  depmod -b "$root" "$kernel"
  for module in virtio_pci virtio_blk ext4 overlay; do
    modprobe -d "$root" -S "$kernel" --show-depends "$module" | while read -r verb path _; do
      name=$(basename "$path" .gz)
      if [ "$verb" = insmod ] && ! grep -qxs "$name" "$initrd/modules/order"; then
        gunzip -c "$path" >"$initrd/modules/$name"
        echo "$name" >>"$initrd/modules/order"
      fi
    done
  done
  cp /code/ops/k8s_snapshots/vm/initrd-init "$initrd/init"
  chmod +x "$initrd/init"
  (cd "$initrd" && find . | cpio -o -H newc 2>/dev/null | gzip -1) >"$images/initrd"
  mkdir -p "$root/work" "$root/net" "$root/code"
  mke2fs -q -F -t ext4 -b 4096 -O ^has_journal -m 0 -d "$root" "$images/base.tmp" 3G
  mv "$images/base.tmp" "$images/base.img"
}

build_assets() {
  apk add -q --no-progress py3-pip nodejs npm
  net=/tmp/net
  mkdir -p "$net/wheels" "$net/src"
  pip download -q --only-binary=:all: -d "$net/wheels" \
    numpy==2.2.6 pandas==2.2.3 scipy==1.15.3 requests==2.32.3 pydantic==2.11.5 \
    asgiref==3.8.1 sqlparse==0.5.3
  wget -q -O "$net/src/django.tar.gz" https://github.com/django/django/archive/refs/tags/5.2.1.tar.gz
  wget -q -O "$net/src/redis.tar.gz" https://github.com/redis/redis/archive/refs/tags/7.2.8.tar.gz
  cp -r /code/ops/k8s_snapshots/vm/webapp "$net/webapp"
  cp -r /code/ops/k8s_snapshots/vm/webapp /tmp/webapp
  (cd /tmp/webapp && npm install --silent --cache "$net/npm-cache" && cp package-lock.json "$net/")
  mke2fs -q -F -t ext4 -b 4096 -O ^has_journal -m 0 -d "$net" "$images/assets.tmp" 2G
  mv "$images/assets.tmp" "$images/assets.img"
}

[ -f "$images/base.img" ] || build_base
[ -f "$images/assets.img" ] || build_assets
cd /code
exec python3 -m ops.k8s_snapshots.vm.host "$@"
