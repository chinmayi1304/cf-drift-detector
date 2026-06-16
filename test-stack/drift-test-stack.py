import os
import aws_cdk as cdk
from aws_cdk import (
    Stack, aws_s3 as s3, aws_ec2 as ec2,
)
from constructs import Construct


class SampleDriftTestStack(Stack):
    def __init__(self, scope: Construct, id: str, **kwargs):
        super().__init__(scope, id, **kwargs)

        bucket = s3.Bucket(
            self, "TestBucket",
            bucket_name=f"drift-test-{self.account}-{self.region}",
            versioned=False,
            removal_policy=cdk.RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        vpc = ec2.Vpc.from_lookup(self, "DefaultVpc", is_default=True)
        sg = ec2.SecurityGroup(
            self, "TestSecurityGroup",
            vpc=vpc,
            description="Drift test security group - defined to allow only HTTPS",
            allow_all_outbound=True,
        )
        sg.add_ingress_rule(
            ec2.Peer.any_ipv4(),
            ec2.Port.tcp(443),
            "HTTPS only - as defined in CDK"
        )

        cdk.CfnOutput(self, "BucketName", value=bucket.bucket_name)
        cdk.CfnOutput(self, "SecurityGroupId", value=sg.security_group_id)


app = cdk.App()
SampleDriftTestStack(app, "SampleDriftTestStack",
    env=cdk.Environment(
        account=os.environ["CDK_DEFAULT_ACCOUNT"],
        region=os.environ["CDK_DEFAULT_REGION"]
    )
)
app.synth()
