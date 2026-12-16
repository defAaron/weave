# weave/egress-proxy: allowlisting CONNECT proxy for agent sandboxes (standard library only).
# Base: the Docker official image from Amazon's public mirror, pinned by digest (see ../README.md).
FROM public.ecr.aws/docker/library/python:3.12-alpine3.20@sha256:25849f9599e06dfe4d11b552e06f5ac4cc2ad342054eb81f7877e611f6f87c66

COPY egress_proxy.py /opt/weave/egress_proxy.py

# The runner overrides --user to match the sandbox uid so the bind-mounted decision log is writable.
USER 1000:1000
EXPOSE 3128
ENTRYPOINT ["python3", "-u", "/opt/weave/egress_proxy.py"]
CMD ["--listen", "0.0.0.0:3128"]
