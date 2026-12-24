import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

// 零额外依赖：用项目已安装的 typescript 把 stageCameraHomography.ts 编译为 CommonJS 后加载。
const source = readFileSync(new URL('../../src/lib/stageCameraHomography.ts', import.meta.url), 'utf8')
const out = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText
const moduleObj = { exports: {} }
new Function('exports', 'require', out)(moduleObj.exports, undefined)
const {
  mulMat3,
  applyMat3,
  solveHomography,
  isQuadValid,
  solveStageHomography,
  composeVideoMatrix3d,
} = moduleObj.exports

let passed = 0, failed = 0
function check(name, fn) {
  try {
    fn()
    console.log('PASS', name)
    passed++
  } catch (error) {
    console.error('FAIL', name, error.message)
    failed++
  }
}
function approx(a, b, eps = 1e-6) {
  assert.ok(Math.abs(a - b) <= eps, a + ' !~ ' + b)
}

// 1. 单位矩阵 / 缩放映射精确还原
check('1 单位矩阵恒等映射', () => {
  const I = [1, 0, 0, 0, 1, 0, 0, 0, 1]
  assert.deepEqual(mulMat3(I, I), I)
  const p = applyMat3(I, 3.5, -2.25)
  approx(p[0], 3.5)
  approx(p[1], -2.25)
  assert.equal(applyMat3([0, 0, 0, 0, 0, 0, 0, 0, 0], 1, 1), null)
})
check('1b 均匀缩放单应矩阵精确还原', () => {
  const scale = 2.5
  const H = [scale, 0, 0, 0, scale, 0, 0, 0, 1]
  const p = applyMat3(H, 4, 6)
  approx(p[0], 10)
  approx(p[1], 15)
})

// 2. 典型斜拍梯形 4 点 -> 40x40 mm 矩形精确求解
check('2 斜拍梯形四点精确求解', () => {
  // 已知世界矩形 4 角
  const corners = [
    [0, 0],
    [40, 0],
    [40, 40],
    [0, 40],
  ]
  // 模拟斜拍后的归一化视频像素（梯形）
  const videoCorners = [
    [0.12, 0.20],
    [0.86, 0.16],
    [0.92, 0.84],
    [0.08, 0.88],
  ]
  const H = solveHomography(videoCorners, corners)
  assert.ok(H, 'solveHomography returned null')
  for (let i = 0; i < 4; i++) {
    const p = applyMat3(H, videoCorners[i][0], videoCorners[i][1])
    assert.ok(p)
    approx(p[0], corners[i][0], 1e-6)
    approx(p[1], corners[i][1], 1e-6)
  }
  assert.ok(isQuadValid(videoCorners))
})

// 3. follow_mark 单点跟台标定全流程数值验证
check('3 follow_mark 单点跟台标定全流程', () => {
  // 真实标定参考时刻台位为 (5,5)，特征点世界坐标恒为 (5,5)。
  // 台位依次走到 (5,5),(35,5),(35,35),(5,35)，每步点击同一烧蚀坑像素。
  // 相机投影关系（用于生成观测像素）：H_base(un, vn) + (x_i - x0, y_i - y0) = (x0, y0)
  // 即 H_base(un_i, vn_i) = (2 x0 - x_i, 2 y0 - y_i)。
  // 我们用一个已知单应矩阵 M0（标定参考时刻的像素->世界）反推观测像素。
  const x0 = 5
  const y0 = 5
  const stagePositions = [
    [5, 5],
    [35, 5],
    [35, 35],
    [5, 35],
  ]
  // 标定参考时刻台位 (5,5)：H_base 把 (0.2,0.3)->(5,5) 等。用一个简单单应构造。
  // 设 H_base(un,vn) = (10*un + 5, 10*vn + 5)（缩放 10，位移 5）。
  const Hbase = [10, 0, 5, 0, 10, 5, 0, 0, 1]
  // 对每个台位，特征点像素满足 H_base(un, vn) = (2*x0 - x_i, 2*y0 - y_i)
  const points = stagePositions.map(([x, y]) => {
    const X = 2 * x0 - x
    const Y = 2 * y0 - y
    const un = (X - 5) / 10
    const vn = (Y - 5) / 10
    return { un, vn, xMm: x, yMm: y }
  })
  const result = solveStageHomography('follow_mark', points, { x: x0, y: y0 })
  assert.ok(result.ok, result.error ?? '')
  const calib = result.calibration
  approx(calib.calibStageX, x0)
  approx(calib.calibStageY, y0)
  // H_base 还原
  approx(calib.matrix[0], 10, 1e-6)
  approx(calib.matrix[4], 10, 1e-6)
  approx(calib.matrix[2], 5, 1e-6)
  approx(calib.matrix[5], 5, 1e-6)

  // 世界->屏幕视图（与 computeScreenGeometry 一致，取一个简单视图）
  const worldToView = { scale: 1, centerX: 20, centerY: 20, innerCenterX: 150, innerCenterY: 66 }
  const videoWidth = 640
  const videoHeight = 480
  const fitted = 1

  const worldToScreen = (x, y) => [
    worldToView.innerCenterX - (x - worldToView.centerX) * worldToView.scale * fitted,
    worldToView.innerCenterY + (y - worldToView.centerY) * worldToView.scale * fitted,
  ]
  // 核心不变式：当位移台位于第 i 个标定台位 (x_i, y_i) 时，
  // 在第 i 步点击的烧蚀坑像素 (un_i, vn_i) 应精确落回特征点世界坐标 (x0, y0) 的屏幕像素。
  for (let i = 0; i < stagePositions.length; i++) {
    const [xi, yi] = stagePositions[i]
    const composed = composeVideoMatrix3d({
      calibration: calib,
      videoWidth,
      videoHeight,
      worldToView,
      fitted,
      followSample: true,
      liveX: xi,
      liveY: yi,
    })
    assert.ok(composed, 'composeVideoMatrix3d returned null')
    const expected = worldToScreen(x0, y0)
    const mapped = applyMat3(composed.matrix, points[i].un * videoWidth, points[i].vn * videoHeight)
    assert.ok(mapped)
    approx(mapped[0], expected[0], 1e-4)
    approx(mapped[1], expected[1], 1e-4)
  }
  // 任意新台位 (liveX=20, liveY=25)：第 1 步点击的激光点像素应精确落在实时十字光标 (20,25) 屏幕像素。
  const liveX = 20
  const liveY = 25
  const composed = composeVideoMatrix3d({
    calibration: calib,
    videoWidth,
    videoHeight,
    worldToView,
    fitted,
    followSample: true,
    liveX,
    liveY,
  })
  assert.ok(composed, 'composeVideoMatrix3d returned null')
  const expectedLaser = worldToScreen(liveX, liveY)
  const laserPixel = points[0]
  const mappedLaser = applyMat3(composed.matrix, laserPixel.un * videoWidth, laserPixel.vn * videoHeight)
  assert.ok(mappedLaser)
  approx(mappedLaser[0], expectedLaser[0], 1e-4)
  approx(mappedLaser[1], expectedLaser[1], 1e-4)
})

// 4. static_quad 固定四角标定 + followSample 开关
check('4a static_quad 固定四角标定', () => {
  const points = [
    { un: 0.1, vn: 0.1, xMm: 0, yMm: 0 },
    { un: 0.9, vn: 0.1, xMm: 40, yMm: 0 },
    { un: 0.9, vn: 0.9, xMm: 40, yMm: 40 },
    { un: 0.1, vn: 0.9, xMm: 0, yMm: 40 },
  ]
  const result = solveStageHomography('static_quad', points, { x: 0, y: 0 })
  assert.ok(result.ok, result.error ?? '')
  approx(result.calibration.calibStageX, 0)
  approx(result.calibration.calibStageY, 0)
  const composed = composeVideoMatrix3d({
    calibration: result.calibration,
    videoWidth: 640,
    videoHeight: 480,
    worldToView: { scale: 1, centerX: 20, centerY: 20, innerCenterX: 150, innerCenterY: 66 },
    fitted: 1,
    followSample: false,
    liveX: 0,
    liveY: 0,
  })
  assert.ok(composed)
  // 角点像素精确映射回世界角点对应的屏幕像素
  const screen = (x, y) => [150 - (x - 20), 66 + (y - 20)]
  for (let i = 0; i < 4; i++) {
    const p = applyMat3(composed.matrix, points[i].un * 640, points[i].vn * 480)
    approx(p[0], screen(points[i].xMm, points[i].yMm)[0], 1e-4)
    approx(p[1], screen(points[i].xMm, points[i].yMm)[1], 1e-4)
  }
})
check('4b static_quad + followSample=true 样品跟随生效', () => {
  const points = [
    { un: 0.1, vn: 0.1, xMm: 0, yMm: 0 },
    { un: 0.9, vn: 0.1, xMm: 40, yMm: 0 },
    { un: 0.9, vn: 0.9, xMm: 40, yMm: 40 },
    { un: 0.1, vn: 0.9, xMm: 0, yMm: 40 },
  ]
  const result = solveStageHomography('static_quad', points, { x: 10, y: 10 })
  assert.ok(result.ok, result.error ?? '')
  approx(result.calibration.calibStageX, 10)
  approx(result.calibration.calibStageY, 10)
  const calib = result.calibration
  const composedTrue = composeVideoMatrix3d({
    calibration: calib,
    videoWidth: 640,
    videoHeight: 480,
    worldToView: { scale: 1, centerX: 20, centerY: 20, innerCenterX: 150, innerCenterY: 66 },
    fitted: 1,
    followSample: true,
    liveX: 30,
    liveY: 30,
  })
  const composedFalse = composeVideoMatrix3d({
    calibration: calib,
    videoWidth: 640,
    videoHeight: 480,
    worldToView: { scale: 1, centerX: 20, centerY: 20, innerCenterX: 150, innerCenterY: 66 },
    fitted: 1,
    followSample: false,
    liveX: 30,
    liveY: 30,
  })
  assert.ok(composedTrue && composedFalse)
  // followSample=true 时 dx=20, dy=20；false 时 dx=0, dy=0。屏幕 X 轴翻转，差异精确为 20 像素（取绝对值）。
  approx(Math.abs(composedTrue.matrix[2] - composedFalse.matrix[2]), 20, 1e-4)
  approx(Math.abs(composedTrue.matrix[5] - composedFalse.matrix[5]), 20, 1e-4)
})

// 5. 共线 4 点 / 重复点明确拒绝并返回中文错误
check('5a 共线四点被拒绝', () => {
  const points = [
    { un: 0.1, vn: 0.1, xMm: 0, yMm: 0 },
    { un: 0.5, vn: 0.5, xMm: 20, yMm: 20 },
    { un: 0.9, vn: 0.9, xMm: 40, yMm: 40 },
    { un: 0.3, vn: 0.3, xMm: 10, yMm: 10 },
  ]
  const result = solveStageHomography('static_quad', points)
  assert.ok(!result.ok)
  assert.equal(result.error, '4 个标定点不能共线或过于接近，请尽量分布在矩形四角')
})
check('5b 重复点被拒绝', () => {
  const points = [
    { un: 0.1, vn: 0.1, xMm: 0, yMm: 0 },
    { un: 0.1, vn: 0.1, xMm: 0, yMm: 0 },
    { un: 0.9, vn: 0.9, xMm: 40, yMm: 40 },
    { un: 0.1, vn: 0.9, xMm: 0, yMm: 40 },
  ]
  const result = solveStageHomography('static_quad', points)
  assert.ok(!result.ok)
  assert.match(result.error, /不能共线或过于接近/)
})
check('5c 点数不足被拒绝', () => {
  const result = solveStageHomography('static_quad', [
    { un: 0.1, vn: 0.1, xMm: 0, yMm: 0 },
    { un: 0.9, vn: 0.9, xMm: 40, yMm: 40 },
  ])
  assert.ok(!result.ok)
  assert.match(result.error, /4 个标定点/)
})

console.log('stage-camera-homography 验收：PASS ' + passed + ' / FAIL ' + failed)
process.exitCode = failed ? 1 : 0
