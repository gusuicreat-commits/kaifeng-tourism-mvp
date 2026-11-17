class MaintenanceError(Exception):
    def __init__(self, status_code, detail, **fields):
        self.status_code = status_code
        self.body = {"detail": detail, **fields}
