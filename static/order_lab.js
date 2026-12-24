const el = id => document.getElementById(id);
const snippets = {
  rules: "核对口径和有效期，计算绝对偏差，再与阈值比较。",
  create: "在事务中读取证据并保存这次核对的快照。",
  review: "先检查重复决定，再重新读取当前证据。依据变化时进入 needs_recheck。",
  routes: "FastAPI 从登录身份获取角色与组织，调用核对服务。"
};
async function request(path, body) {
  const response = await fetch(path, body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {});
  const value = await response.json();
  if (!response.ok) throw Error(value.detail || response.status);
  return value;
}
async function show(key) {
  const blocks = await request("/practice/code/"+key);
  el("description").textContent = snippets[key];
  el("source").textContent = blocks.map(block =>
    block.file+"\n"+block.source.trimEnd().split("\n").map((line,i)=>
      String(block.line+i).padStart(3)+"  "+line).join("\n")
  ).join("\n\n");
  el("source").scrollTop=0;
}
for(const key of Object.keys(snippets)) el(key).onclick=()=>show(key);
show("rules");
let task, changed=false;
const login = account => request("/api/login",{account,password:el("password").value||"demo-2026"});
async function step(key) {
  for(const id of ["start","change","approve","retry"]) el(id).disabled=true;
  try {
    if(key==="start"){
      await login("lin");
      task=await request("/api/reconciliations",{order_number:"PO-1042"});
      changed=false;
      const order=task.evidence.order;
      el("history").textContent+="\n"+order.version+" · "+order.price+" 元，偏差 "+Number(task.result.deviation)*100+"%，总差额 "+task.result.total_delta+" 元\n";
      el("status").textContent="待审批。第一轮直接批准，第二轮先改价。";
      await show("rules");
    } else if(key==="change"){
      const order=await request("/practice/change/"+task.id,{});
      changed=true;
      el("history").textContent+="当前订单已变更为 "+order.version+" · "+order.price+" 元\n";
      el("status").textContent="现在批准原快照，观察版本校验。";
      el("raw").textContent=JSON.stringify(order,null,2);
      await show("review");
      return;
    } else {
      await login("chen");
      task=await request("/api/reconciliations/"+task.id+"/decision",{action:"approve",comment:"确认当前快照价差"});
      el("history").textContent+=(key==="retry"?"重复提交":"审批")+" → "+task.status+" · "+task.id.slice(0,8)+"\n";
      el("status").textContent=task.status==="approved"?"审批通过。可重发验证幂等，或重新发起下一轮。":"需要重新核对。旧审批已记录，点击发起核对读取最新版本。";
      await show("review");
    }
    el("raw").textContent=JSON.stringify(task,null,2);
  }catch(error){el("status").textContent=error.message;}
  finally{
    el("start").disabled=false;
    el("approve").disabled=task?.status!=="awaiting_approval";
    el("change").disabled=changed||el("approve").disabled;
    el("retry").disabled=!task?.decision;
  }
}
for(const key of ["start","change","approve","retry"]) el(key).onclick=()=>step(key);
