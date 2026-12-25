# A server of someone's own, for the People tests (tests/people/README.md): sshd, sudo and the system's own account
# tools, nothing else. SYSTEM picks which: debian, ubuntu or fedora. The bases are pinned by digest.
ARG SYSTEM=debian
FROM mirror.gcr.io/library/debian:13-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS debian
FROM mirror.gcr.io/library/ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS ubuntu
FROM mirror.gcr.io/library/fedora:latest@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c AS fedora

FROM ${SYSTEM}
COPY setup.sh /tmp/setup.sh
RUN sh /tmp/setup.sh && rm /tmp/setup.sh
EXPOSE 22
CMD ["/usr/sbin/sshd", "-D", "-e"]
