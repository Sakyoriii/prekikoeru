import { task } from './lib';
import type { Task } from './types';

export const seedTasks: Task[] = [
  task({rj:'RJ01073321', title:'【KU100】添い寝_総集編', size:4.2, state:'running', p:62, t:'1:24', stage:'解压 · disc2/bonus.zip', open:true, kids:[
    task({rj:'RJ01073322', title:'disc2_おまけ', size:1.1, state:'running', p:38, t:'0:41', stage:'解压中'}),
    task({rj:'RJ01073323', title:'disc3_特典', size:0.6, state:'queued', stage:'排队'}),
  ]}),
  task({rj:'RJ01055577', title:'【耳元】雨音と呼吸_完全版', size:2.8, state:'failed', t:'0:19', stage:'CRC 校验失败 · 分卷 2', open:true, kids:[
    task({rj:'RJ01055578', title:'bonus_雨音素材', size:0.3, state:'failed', t:'0:04', stage:'CRC 校验失败 · 分卷 2'}),
  ]}),
  task({rj:'RJ01098812', title:'【囁き】シチュエーションボイス', size:1.9, state:'password', t:'0:07', stage:'需要密码 · 3 个分卷'}),
  task({rj:'RJ01004455', title:'全年齢_作業用BGM_vol.3', size:3.1, state:'running', p:78, t:'2:10', stage:'去套娃 · 2 层', kids:[
    task({rj:'RJ01004456', title:'作業用BGM_vol.3_特典', size:0.2, state:'queued', stage:'排队'}),
  ]}),
  task({rj:'RJ01033210', title:'【DL限定】おやすみ前の30分_特典', size:1.4, state:'attention', t:'0:12', stage:'元数据缺失 · 保留原名'}),
  task({rj:'RJ01066781', title:'【豪華版】耳マッサージ_全12話', size:6.7, state:'done', t:'5:38', stage:'完成', kids:[
    task({rj:'RJ01066782', title:'全12話_disc2', size:1.2, state:'done', t:'1:02', stage:'完成'}),
    task({rj:'RJ01066783', title:'全12話_特典', size:0.4, state:'done', t:'0:21', stage:'完成'}),
  ]}),
  task({rj:'RJ01022200', title:'ASMR_生活音_素材集', size:0.9}),
  task({rj:'RJ01088123', title:'【密着】朝まで一緒_おまけ', size:2.2, state:'done', t:'1:47', stage:'完成'}),
  task({rj:'RJ01045566', title:'【催眠】深い眠りへ_完全版', size:5.5, state:'running', p:91, t:'4:02', stage:'重命名 · 补 RJ 号'}),
  task({rj:'RJ01091100', title:'雨の日_カフェ_ASMR', size:1.6, state:'skipped', t:'0:01', stage:'已存在 · 跳过'}),
  task({rj:'RJ01037812', title:'【耳かき】癒しの時間_総集編', size:3.3, state:'done', t:'2:55', stage:'完成'}),
  task({rj:'RJ01054321', title:'【ASMR】心音と呼吸_高音質', size:2.0, state:'running', p:15, t:'0:22', stage:'解压 · 1/3'}),
  task({rj:'RJ01066612', title:'【添い寝】静かな夜_ロング版', size:4.8, state:'done', t:'4:06', stage:'完成'}),
  task({rj:'RJ01078901', title:'【耳元】吐息とささやき_総集編', size:2.6}),
  task({rj:'RJ01081234', title:'作業用_環境音_雨と焚き火', size:1.2, state:'done', t:'0:58', stage:'完成'}),
  task({rj:'RJ01093456', title:'【CV】あまあま_添い寝ボイス', size:2.9}),
  task({rj:'RJ01012345', title:'【ASMR】耳掃除_至高の30分', size:1.8, state:'done', t:'1:31', stage:'完成'}),
  task({rj:'RJ01023456', title:'【密着】朝の支度_生活音', size:2.3}),
  task({rj:'RJ01034567', title:'【癒し】波の音_完全版', size:1.1, state:'done', t:'0:49', stage:'完成'}),
  task({rj:'RJ01045678', title:'【耳元】ささやき_全10話', size:3.6, state:'done', t:'3:12', stage:'完成'}),
  task({rj:'RJ01056789', title:'眠れる_ピアノ_ヒーリング', size:0.8, state:'done', t:'0:36', stage:'完成'}),
  task({rj:'RJ01067890', title:'【ASMR】焚き火と呼吸', size:1.4}),
  task({rj:'RJ01078912', title:'【添い寝】雨音_ロング', size:2.1, state:'done', t:'1:58', stage:'完成'}),
  task({rj:'RJ01089123', title:'【CV】おはよう_モーニングコール', size:0.7, state:'done', t:'0:27', stage:'完成'}),
  task({rj:'RJ01091234', title:'【耳かき】極上_60分', size:2.5}),
  task({rj:'RJ01013457', title:'環境音_図書館_3時間', size:1.9, state:'done', t:'1:44', stage:'完成'}),
  task({rj:'RJ01024680', title:'【ASMR】心音_完全収録', size:1.3, state:'done', t:'1:12', stage:'完成'}),
  task({rj:'RJ01035791', title:'【囁き】寝かしつけ_全8話', size:2.7}),
];
