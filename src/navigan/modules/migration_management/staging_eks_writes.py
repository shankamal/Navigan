"""Exact sealed POST transport. No arbitrary mutation method or retry."""
import json
import re
from http.client import HTTPSConnection, HTTPException

from .staging_eks_reads import EksStagingReadTransport
from .staging_execution import ordered_tasks, owned_identity
from .staging_readiness import _path
from .validation_preparation import require, PreparationError, digest


class EksStagingWriteTransport:
    def __init__(self, *, scope, task_inputs, target_id, registered_arn, region, allowed_namespaces,
                 role_arn, session):
        self.read = EksStagingReadTransport(scope=scope,target_id=target_id,registered_arn=registered_arn,
            region=region,allowed_namespaces=allowed_namespaces,role_arn=role_arn,session=session)
        self.tasks = {task.taskId:(key,doc,task.inputDigest) for task,key,doc in ordered_tasks(scope,task_inputs)}

    def get(self,path):
        return self.read.get(path)

    def create(self,task_id):
        require(task_id in self.tasks,"STAGING_CREATE_NOT_AUTHORIZED")
        key,doc,pin=self.tasks[task_id]
        require(digest(doc)==pin,"STAGING_CREATE_INPUT_CHANGED")
        token=self.read.token_provider()
        require(isinstance(token,str) and re.fullmatch(r"k8s-aws-v1[.][A-Za-z0-9_-]+",token),
                "STAGING_TARGET_TOKEN_INVALID")
        payload=json.dumps(doc,separators=(",",":"),ensure_ascii=False).encode("utf-8")
        require(0<len(payload)<=2_000_000,"STAGING_CREATE_INPUT_TOO_LARGE")
        conn=HTTPSConnection(self.read.host,timeout=8,context=self.read.tls)
        try:
            conn.request("POST",_path(key).rsplit("/",1)[0],body=payload,headers={
                "Accept":"application/json","Content-Type":"application/json","Authorization":f"Bearer {token}"})
            response=conn.getresponse()
            # Never retry, update, replace or adopt a 409. Transport uncertainty
            # is an unresolved durable intent, not a successful receipt.
            require(response.status==201,"STAGING_CREATE_NOT_CONFIRMED")
            raw=response.read(2_000_001)
            require(len(raw)<=2_000_000,"STAGING_CREATE_RESPONSE_TOO_LARGE")
            try:
                obj=json.loads(raw)
            except (ValueError,UnicodeError):
                raise PreparationError("STAGING_CREATE_RESPONSE_INVALID") from None
            return owned_identity(key,obj)
        except (OSError,HTTPException):
            raise PreparationError("STAGING_CREATE_OUTCOME_UNCERTAIN") from None
        finally:
            conn.close()
