(function(root){
 'use strict';
 const pages=new Set(['/','/approvals','/myuplink','/agent-permissions','/api-docs']);
 function safeDestination(value){
  if(typeof value!=='string'||value.length>2048||!value.startsWith('/')||value.startsWith('//')||/[\\\u0000-\u0020\u007f]/.test(value))return '/';
  try{const url=new URL(value,root.location.origin);return url.origin===root.location.origin&&pages.has(url.pathname)?url.pathname+url.search+url.hash:'/'}catch{return '/'}
 }
 function returnTo(){return safeDestination(new URLSearchParams(root.location.search).get('next'))}
 function signIn(){const to=safeDestination(root.location.pathname+root.location.search+(root.location.hash||''));root.location.assign('/login?next='+encodeURIComponent(to))}
 root.HomeAuth={safeDestination,returnTo,signIn};
})(typeof window==='undefined'?globalThis:window);
