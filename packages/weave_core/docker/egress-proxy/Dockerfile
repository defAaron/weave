# weave/egress-proxy: allowlisting CONNECT proxy for agent sandboxes (standard library only).
# Base pinned by tag; pin by digest before results are published (see ../README.md).
FROM python:3.12-alpine3.20

COPY egress_proxy.py /opt/weave/egress_proxy.py

# The runner overrides --user to match the sandbox uid so the bind-mounted decision log is writable.
USER 1000:1000
EXPOSE 3128
ENTRYPOINT ["python3", "-u", "/opt/weave/egress_proxy.py"]
CMD ["--listen", "0.0.0.0:3128"]
