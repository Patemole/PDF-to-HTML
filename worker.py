# worker_pdf_to_html/worker.py
import os
import time
import base64
import tempfile
import subprocess
import json
import uuid
import shutil
from dotenv import load_dotenv
from supabase import create_client, Client
from bs4 import BeautifulSoup, Comment

# Load environment variables
load_dotenv()

# Supabase Configuration
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise ValueError("Supabase URL and Key must be set in the environment variables.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# Docker configuration
DOCKER_IMAGE = os.environ.get("PDF2HTMLEX_DOCKER_IMAGE", "pdf2htmlex:latest")


def sanitize_html(html: str) -> str:
    """Clean the pdf2htmlEX output to remove scripts and comments."""
    soup = BeautifulSoup(html, 'html.parser')

    for tag in soup(['script']):
        tag.decompose()

    for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
        comment.extract()

    return str(soup)


def process_pdf_to_html_job(job: dict):
    """
    Process a single pdf_to_html job.
    
    Args:
        job: Job dictionary from database
    """
    job_id = job['id']
    payload = job.get('payload', {})
    
    print(f"Processing job {job_id}...")
    
    # Create a unique volume name for this job
    volume_name = f"pdf_work_{uuid.uuid4().hex[:12]}"
    
    try:
        # 1. Extract PDF data from payload
        filename = payload.get('filename', 'document.pdf')
        file_base64 = payload.get('file_base64')
        
        if not file_base64:
            error_msg = "file_base64 missing in payload"
            print(f"❌ {error_msg}")
            supabase.table('jobs').update({
                'status': 'failed',
                'error': error_msg
            }).eq('id', job_id).execute()
            return
        
        # 2. Decode base64 to PDF bytes
        try:
            pdf_bytes = base64.b64decode(file_base64)
            print(f"✅ PDF decoded: {len(pdf_bytes)} bytes")
        except Exception as e:
            error_msg = f"Failed to decode base64: {str(e)}"
            print(f"❌ {error_msg}")
            supabase.table('jobs').update({
                'status': 'failed',
                'error': error_msg
            }).eq('id', job_id).execute()
            return
        
        # 3. Create a Docker volume for this job
        print(f"📦 Creating Docker volume: {volume_name}")
        create_volume_result = subprocess.run(
            ["docker", "volume", "create", volume_name],
            capture_output=True,
            text=True
        )
        
        if create_volume_result.returncode != 0:
            error_msg = f"Failed to create Docker volume: {create_volume_result.stderr}"
            print(f"❌ {error_msg}")
            supabase.table('jobs').update({
                'status': 'failed',
                'error': error_msg
            }).eq('id', job_id).execute()
            return
        
        try:
            # 4. Write PDF to the volume using a helper container
            print(f"📝 Writing PDF to volume...")
            input_pdf_path = "/work/input.pdf"
            
            # Use a temporary container to write the PDF to the volume
            # Ensure directory exists and write the file using dd for binary data
            write_result = subprocess.run(
                [
                    "docker", "run", "--rm", "-i",
                    "-v", f"{volume_name}:/work",
                    "alpine:latest",
                    "sh", "-c", f"mkdir -p /work && cat > {input_pdf_path}"
                ],
                input=pdf_bytes,
                capture_output=True,
                text=False  # Must be False when passing bytes
            )
            
            if write_result.returncode != 0:
                stderr_text = write_result.stderr.decode('utf-8', errors='replace') if write_result.stderr else 'No stderr'
                error_msg = f"Failed to write PDF to volume: {stderr_text}"
                print(f"❌ {error_msg}")
                supabase.table('jobs').update({
                    'status': 'failed',
                    'error': error_msg
                }).eq('id', job_id).execute()
                return
            
            # Verify the file was written correctly and check size
            expected_size = len(pdf_bytes)
            verify_result = subprocess.run(
                [
                    "docker", "run", "--rm",
                    "-v", f"{volume_name}:/work",
                    "alpine:latest",
                    "sh", "-c", f"test -f {input_pdf_path} && stat -c%s {input_pdf_path}"
                ],
                capture_output=True,
                text=True
            )
            
            if verify_result.returncode != 0:
                error_msg = f"PDF file was not written to volume correctly"
                print(f"❌ {error_msg}")
                print(f"   Verification output: {verify_result.stdout} {verify_result.stderr}")
                supabase.table('jobs').update({
                    'status': 'failed',
                    'error': error_msg
                }).eq('id', job_id).execute()
                return
            
            actual_size = int(verify_result.stdout.strip())
            if actual_size != expected_size:
                error_msg = f"PDF file size mismatch: expected {expected_size} bytes, got {actual_size} bytes"
                print(f"❌ {error_msg}")
                supabase.table('jobs').update({
                    'status': 'failed',
                    'error': error_msg
                }).eq('id', job_id).execute()
                return
            
            print(f"✅ PDF written to volume: {actual_size} bytes (verified)")
            
            # 5. Run pdf2htmlEX via Docker
            output_html_path = "/work/output.html"
            docker_cmd = [
                "docker", "run", "--rm",
                "-v", f"{volume_name}:/work",
                DOCKER_IMAGE,
                input_pdf_path,  # Input PDF
                "--dest-dir", "/work", #Output directory
                "--embed", "cCfFiIjJoO",  # Embed CSS, fonts, images, JS, outline
                "--fit-width", "800"  # Max width 800px
            ]
            
            print(f"🔄 Running pdf2htmlEX: {' '.join(docker_cmd)}")
            result = subprocess.run(
                docker_cmd,
                capture_output=True,
                text=True,
                timeout=300  # 5 minute timeout
            )
            
            if result.returncode != 0:
                error_msg = f"pdf2htmlEX failed: {result.stderr}"
                print(f"❌ {error_msg}")
                print(f"   stdout: {result.stdout[:500]}")
                supabase.table('jobs').update({
                    'status': 'failed',
                    'error': error_msg
                }).eq('id', job_id).execute()
                return
            
            # 6. Read the generated HTML from the volume
            output_html_path = "/work/input.html"  # Changed from output.html
            print(f"📖 Reading HTML from volume...")
            read_result = subprocess.run(
                [
                    "docker", "run", "--rm",
                    "-v", f"{volume_name}:/work",
                    "alpine:latest",
                    "cat", output_html_path
                ],
                capture_output=True,
                text=False  # Get bytes first for more reliable handling
            )
            
            if read_result.returncode != 0 or not read_result.stdout:
                error_msg = "HTML file was not generated or could not be read"
                print(f"❌ {error_msg}")
                stderr_text = read_result.stderr.decode('utf-8', errors='replace') if read_result.stderr else 'No stderr'
                print(f"   stderr: {stderr_text[:500]}")
                supabase.table('jobs').update({
                    'status': 'failed',
                    'error': error_msg
                }).eq('id', job_id).execute()
                return
            
            # Decode bytes to string
            html_content = read_result.stdout.decode('utf-8', errors='replace')
            print(f"✅ HTML generated: {len(html_content)} characters")

            sanitized_html = sanitize_html(html_content)
            print(f"🧼 Sanitized HTML length: {len(sanitized_html)} characters")
            
            # 7. Update job with result
            result_data = {
                'html': sanitized_html,
                'filename': filename,
                'variable_delimiter': payload.get('variable_delimiter')
            }
            
            supabase.table('jobs').update({
                'status': 'done',
                'result': result_data
            }).eq('id', job_id).execute()
            
            print(f"✅ Job {job_id} completed successfully")
            
        finally:
            # Cleanup: Remove the Docker volume
            print(f"🧹 Cleaning up volume: {volume_name}")
            cleanup_result = subprocess.run(
                ["docker", "volume", "rm", volume_name],
                capture_output=True,
                text=True
            )
            if cleanup_result.returncode != 0:
                print(f"⚠️ Warning: Failed to remove volume {volume_name}: {cleanup_result.stderr}")
                
    except Exception as e:
        error_msg = f"Unexpected error: {str(e)}"
        print(f"❌ {error_msg}")
        import traceback
        traceback.print_exc()
        
        # Try to cleanup volume on error
        try:
            subprocess.run(["docker", "volume", "rm", volume_name], 
                         capture_output=True, timeout=5)
        except:
            pass
        
        supabase.table('jobs').update({
            'status': 'failed',
            'error': error_msg
        }).eq('id', job_id).execute()


def main():
    """
    Main worker loop - polls database for pdf_to_html jobs.
    """
    print("🚀 PDF to HTML Worker started. Looking for pending jobs...")
    
    while True:
        try:
            # 1. Find a pending pdf_to_html job
            response = (supabase.table('jobs')
                       .select('*')
                       .eq('status', 'pending')
                       .eq('type', 'pdf_to_html')  # Only process pdf_to_html jobs
                       .limit(1)
                       .execute())
            
            if response.data:
                job = response.data[0]
                job_id = job['id']
                
                # 2. Lock the job using CAS (Compare-And-Swap)
                # Try to update status from 'pending' to 'processing'
                update_response = (supabase.table('jobs')
                                  .update({'status': 'processing'})
                                  .eq('id', job_id)
                                  .eq('status', 'pending')  # Only update if still pending
                                  .execute())
                
                if update_response.data:
                    # Successfully locked the job
                    print(f"✅ Locked job {job_id}, processing...")
                    process_pdf_to_html_job(job)
                else:
                    # Job was already taken by another worker
                    print(f"⚠️ Job {job_id} was already taken by another worker")
            else:
                # No pending jobs, wait a bit
                time.sleep(5)
                
        except Exception as e:
            print(f"❌ Error in main loop: {e}")
            import traceback
            traceback.print_exc()
            time.sleep(10)  # Wait longer on error


if __name__ == "__main__":
    main()
