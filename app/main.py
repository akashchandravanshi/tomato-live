from fastapi import FastAPI

app = FastAPI(
    title="Tomato Live API",
    description="Order Dispatch and Live Tracking Backend",
    version="1.0.0",
)


@app.get("/")
def root():
    return {
        "message": "Tomato Live API is running!",
        "status": "healthy",
    }