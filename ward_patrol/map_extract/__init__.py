"""平面图草案自动提取：从上传的病房平面图识别墙线、床位与大件家具，生成可在编辑器校核的草案地图。

第一版为传统几何提取（numpy + Pillow，不依赖 torch / OpenCV）：
行列投影找水平、垂直墙线；连通域找内部矩形块，按尺寸比例区分床位与家具。
识别结果只是草案，墙缺口、门、小件家具仍需人工在编辑器里校核补全。
"""
from ward_patrol.map_extract.extract import extract_plan, decode_data_url

__all__ = ['extract_plan', 'decode_data_url']
