initializeCredentialPeek();
const destination=HomeAuth.returnTo();
if(destination.startsWith('/approvals'))document.querySelector('#login-intro').textContent='Sign in to review the requested change.';
// A link from another app can initially omit the Strict session cookie. Check
// again from this same-origin page before asking an already signed-in owner.
fetch('/api/auth/session',{cache:'no-store',credentials:'same-origin',headers:{'X-Dashboard-Request':'1'},signal:AbortSignal.timeout(15000)}).then(response=>{if(response.ok)location.replace(destination)}).catch(()=>{});
document.querySelector('#sign-in').onsubmit=async event=>{event.preventDefault();const input=document.querySelector('#password'),button=document.querySelector('#sign-in button[type=submit]');const password=input.value;resetCredentialFields();button.disabled=true;try{const response=await fetch('/api/auth/login',{signal:AbortSignal.timeout(55000),method:'POST',headers:{'Content-Type':'application/json','X-Dashboard-Request':'1'},body:JSON.stringify({password})});const data=await response.json();if(!response.ok)throw Error(data.error||'Sign-in failed.');location.replace(destination)}catch(error){document.querySelector('#status').textContent=error.message}finally{button.disabled=false}};
