# syntax=docker/dockerfile:1.7
# Both arguments are mandatory digest-pinned immutable release inputs.
# Reuse only the reviewed Terraform executable and Python dependencies from
# the existing runner image; do not copy its scripts or Terraform modules.
ARG TERRAFORM_SOURCE_IMAGE
ARG RUNTIME_IMAGE
FROM ${TERRAFORM_SOURCE_IMAGE} AS toolchain
FROM ${RUNTIME_IMAGE}
ARG TERRAFORM_SOURCE_IMAGE
ARG RUNTIME_IMAGE
RUN printf '%s\n' "$TERRAFORM_SOURCE_IMAGE" | grep -Eq '@sha256:[0-9a-f]{64}$' \
    && printf '%s\n' "$RUNTIME_IMAGE" | grep -Eq '@sha256:[0-9a-f]{64}$' \
    && addgroup -S navigan && adduser -S -G navigan navigan \
    && mkdir -p /opt/navigan/runner /opt/navigan/src/navigan/modules/environment_management
COPY --from=toolchain /usr/local/bin/terraform /usr/local/bin/terraform
COPY --from=toolchain /opt/venv /opt/venv
COPY src/navigan/modules/environment_management/bootstrap_contract.py \
     src/navigan/modules/environment_management/bootstrap_spec.py \
     src/navigan/modules/environment_management/bootstrap_authorization.py \
     src/navigan/modules/environment_management/bootstrap_apply_authorization.py \
     src/navigan/modules/environment_management/bootstrap_dispatch.py \
     /opt/navigan/src/navigan/modules/environment_management/
COPY provisioning/bootstrap_runner/main.py provisioning/bootstrap_runner/executor.py \
     provisioning/bootstrap_runner/.terraform.lock.hcl /opt/navigan/runner/
ENV PYTHONPATH=/opt/navigan/src PYTHONDONTWRITEBYTECODE=1
RUN /usr/local/bin/terraform version | head -n 1 | grep -Fx 'Terraform v1.16.2' \
    && /opt/venv/bin/python -c 'import boto3; from navigan.modules.environment_management.bootstrap_contract import Binding'
USER navigan
WORKDIR /opt/navigan/runner
