"""One exception identity in imported adapters and the -m worker entrypoint."""
class Boundary(Exception):
    def __init__(self,state):self.state=state
