import aws_cdk as core
import aws_cdk.assertions as assertions

from advanced_chatbot.advanced_chatbot_stack import AdvancedChatbotStack

# example tests. To run these tests, uncomment this file along with the example
# resource in advanced_chatbot/advanced_chatbot_stack.py
def test_sqs_queue_created():
    app = core.App()
    stack = AdvancedChatbotStack(app, "advanced-chatbot")
    template = assertions.Template.from_stack(stack)

#     template.has_resource_properties("AWS::SQS::Queue", {
#         "VisibilityTimeout": 300
#     })
