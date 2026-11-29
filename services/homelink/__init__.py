"""Homelink: the only way from the cloud (AWS) into the home.

The home opens one WebSocket to the cloud (`homelink.bridge`); the cloud's relay (`homelink.relay`)
listens on the home's own ports and forwards each allowed HTTP request over it. `homelink.rules`
is the allowlist both ends check and the frame format they share.
"""
