FROM public.ecr.aws/amazonlinux/amazonlinux:2023
RUN dnf -y install awscli-2 jq tar gzip findutils shadow-utils && dnf clean all
RUN useradd --uid 10001 --create-home bootstrap
COPY --chmod=0555 install-connector.sh entrypoint.sh /opt/navigan/
USER 10001
WORKDIR /home/bootstrap
ENTRYPOINT ["/opt/navigan/entrypoint.sh"]
