from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from .models import GenerateRequest, GenerateResponse, VerifyRequest, VerifyResponse
from .core.orchestrator import PipelineOrchestrator

app = FastAPI(title="SVD-FirmwareGuard API", version="2.0.0")
orchestrator = PipelineOrchestrator(svd_dir="svd_data")


@app.get("/api/mcus")
def get_available_mcus():
    """Returns all .svd chip models placed in the svd_data folder."""
    return {"mcus": orchestrator.list_available_mcus()}


@app.post("/api/generate", response_model=GenerateResponse)
def generate_firmware(request: GenerateRequest):
    """SVD-grounded generation + deterministic verification + auto-fix retries."""
    try:
        return orchestrator.execute_pipeline(
            mcu_name=request.mcu_name,
            user_prompt=request.prompt,
            max_retries=request.max_retries
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Pipeline execution error: {str(e)}")


@app.post("/api/verify", response_model=VerifyResponse)
def verify_firmware(request: VerifyRequest):
    """Checks hand-written (or any) C firmware against the SVD. No LLM involved."""
    try:
        return orchestrator.verify_code(request.mcu_name, request.code)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Verification error: {str(e)}")


# Serve the aesthetic frontend dashboard
app.mount("/static", StaticFiles(directory="frontend"), name="static")


@app.get("/")
def serve_dashboard():
    return FileResponse("frontend/index.html")
