export const pages = {home:'质量总览', experiments:'实验管理', special:'专项评测', data:'数据集', issues:'问题回流', schedule:'自动化'}
const uuidPattern = '[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}'
const uuid = new RegExp('^'+uuidPattern+'$')
export const evaluationRoute = '/evaluations/:area(plans|datasets|issues|automation|rules|experiments)?'
  + '/:entry(new|matrix|'+uuidPattern+')?/:batch('+uuidPattern+')?'
export function validDestination({area,entry,batch}) {
  return (!entry || area==='experiments') && (!batch || entry==='matrix')
}
const paths = {home:'',experiments:'/experiments',special:'/plans',data:'/datasets',issues:'/issues',schedule:'/automation',rules:'/rules',create:'/experiments/new',matrix:'/experiments/matrix',report:'/experiments'}
export const evalPath = (key,id) => '/evaluations'+paths[key]+(id?'/'+id:'')
export function evalPage(path) {
  return Object.keys(paths).find(key=>evalPath(key)===path.replace(/\/$/,'')) ||
    (path.startsWith(evalPath('matrix')+'/')?'matrix':'report')
}
export const validId = id=>typeof id==='string' && uuid.test(id)
export const isMatrix = r=>r.scope==='rag_matrix'
export function recallLabel(r) {
  const scores=r.summary.recall5
  return scores?.F==null?'暂无排名':'F 组 Recall@5 '+(scores.F*100).toFixed(1)+'%'
}
