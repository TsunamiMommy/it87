#!/usr/bin/env python3
"""Host-side tests of the actual curve functions extracted from it87.c.
No hardware I/O, and no kernel module build. Run on a clean QA checkout.
"""
import argparse, os, pathlib, shlex, shutil, subprocess, tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("source", nargs="?", default="it87.c", type=pathlib.Path)
parser.add_argument("--cc", default=os.environ.get("CC", "gcc"),
                    help="C compiler (e.g. gcc, clang, clang-21)")
parser.add_argument("--sanitize", action="store_true",
                    help="Enable ASan/UBSan")
args = parser.parse_args()
compiler = shlex.split(args.cc)
if not compiler or not shutil.which(compiler[0]):
    parser.error(f"Compiler unavailable: {args.cc}")
subprocess.run([*compiler, "--version"], check=True)
s = args.source.read_text()
def between(a,b):
    return s[s.index(a):s.index(b,s.index(a))]
structs=between('#define IT87_CURVE_MAX_REGS','struct it87_devices {')
core=between('enum it87_curve_engine {','static umode_t it87_pwm_is_visible')
pre=r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <stddef.h>
#include <limits.h>
#include <sys/types.h>
typedef uint8_t u8;
typedef int8_t s8;
typedef uint16_t u16;
typedef unsigned umode_t;
#define NUM_PWM 7
#define NUM_TEMP 6
#define IT87_MIRROR_TEMP_FIRST NUM_TEMP
#define IT87_MIRROR_TEMP_COUNT 9
#define IT87_H2RAM_G3_VECTOR_SIZE 43
#define IT87_SMARTFAN_ENABLE 0x947
#define H2RAM_LOW_BOUND 0x800
#define H2RAM_HI_BOUND 0xfff
#define REG_4E 0x4e
#define BIT(x) (1UL << (x))
#define fallthrough __attribute__((fallthrough))
#define GENMASK(h,l) (((~0UL) >> (sizeof(long)*8-1-(h))) & (~0UL << (l)))
#define ARRAY_SIZE(x) (sizeof(x)/sizeof((x)[0]))
#define max(a,b) ((a) > (b) ? (a) : (b))
#define clamp_val(v,lo,hi) ((v)<(lo)?(lo):(v)>(hi)?(hi):(v))
#define DIV_ROUND_CLOSEST(x,y) (((x)+(y)/2)/(y))
#define TEMP_TO_REG(x) ((int)((x) >= 0 ? ((x)+500)/1000 : ((x)-500)/1000))
#define is_power_of_2(x) ((x) && !((x)&((x)-1)))
#define __ffs(x) __builtin_ctzl(x)
#define pr_err(...) fprintf(stderr, __VA_ARGS__)
#define IT87_REG_FAN_MAIN_CTRL 0x13
#define IT87_REG_FAN_CTL 0x14
#define IT87_EXTVEC_B2_ENABLE(n,v) (0x212+(n)*0x10+(v)*4)
#define IT87_EXTVEC_B3_ENABLE(n) (0x31c+(n)*0x10)
static const u8 IT87_REG_PWM[] = {0x15,0x16,0x17,0x7f,0xa7,0xaf};
static const u8 IT87_REG_PWM_DUTY[] = {0x63,0x6b,0x73,0x7b,0xa3,0xab};
static const u8 IT87_REG_AUTO_BASE[] = {0x60,0x68,0x70,0x78,0xa0,0xa8};
enum chips {it8686,it8688,it8689,it8696,it8698,it8620};
enum {IT87_H2RAM_SF_NONE,IT87_H2RAM_SF_G1,IT87_H2RAM_SF_G2,IT87_H2RAM_SF_G3};
'''
mock=r'''
struct it87_data {
  enum chips type;
  u8 revision,has_pwm,has_temp,pwm_num_temp_map,pwm_temp_map_mask,pwm_temp_map_shift;
  int h2ram_sf_gen; bool ecio_h2ram, valid, suspend_defaults_restored, h2ram_smartfan_orig_valid;
  u8 sioaddr, pwm_override_mask, h2ram_smartfan_orig;
  bool h2ram_vector_saved[7], pwm_state_saved[7], extvec_enable_saved[7], h2ram_manual_flat[7];
  u8 h2ram_curve_saved[7][43], pwm_ctrl_saved[7], pwm_duty_saved[7], extvec_saved[7][4];
  u8 fan_ctl_saved_bits, pwm_modified[7],h2ram_pwm_mode[7],h2ram_temp_saved[7],pwm_override_duty[7];
  const u8 *REG_PWM;
  struct it87_curve_image curve_pending[7],curve_recovery[7];
  struct it87_curve_points curve_points[7];
  int (*read)(struct it87_data *,u16);
  void (*write)(struct it87_data *,u16,u8);
  u8 regs[4096]; int fail_reg; int fail_count; int writes;
};
static int read_reg(struct it87_data*d,u16 r){assert(r<4096);return d->regs[r];}
static void write_reg(struct it87_data*d,u16 r,u8 v){assert(r<4096);d->writes++;if(r==d->fail_reg&&d->fail_count){d->fail_count--;return;}d->regs[r]=v;}
static bool gigabyte_platform_valid(void){return true;}
static bool has_newer_autopwm(const struct it87_data*d){return true;}
static bool it87_uses_h2ram_vectors(const struct it87_data*d,int n){return d->h2ram_sf_gen>=IT87_H2RAM_SF_G2;}
static u16 it87_h2ram_vector_base(const struct it87_data*d,int n){return n<3?0x950+n*(d->h2ram_sf_gen==IT87_H2RAM_SF_G2?0x10:0x30):0xc30+(n-3)*0x30;}
static int it87_h2ram_curve_size(const struct it87_data*d){return d->h2ram_sf_gen==IT87_H2RAM_SF_G2?12:43;}
static u16 it87_h2ram_private_temp(const struct it87_data*d,int n){return n<3?0x90b+n:0xc04+n-3;}
static bool it87_has_shared_fan_ctl(const struct it87_data*d,int n){return n<3;}
static bool has_h2ram_direct(const struct it87_data*d){return true;}
static int it87_ecio_read(struct it87_data*d,u16 r){return -EIO;}
static void it87_ecio_write(struct it87_data*d,u16 r,u8 v){}
static int it87_bridge_read(struct it87_data*d,u16 r){return -EIO;}
static int it87_h2ram_read(struct it87_data*d,u16 r){return -EIO;}
static int it87_ecio_read_once(u16 r,u8*p){return -EIO;}
static int it87_ecio_write_once(u16 r,u8 v){return -EIO;}
static int it87_h2_global_use_slot(int v){return -EIO;}
static int it87_mmio_read(struct it87_data*d,u16 r){return -EIO;}
static int it87_ecio_lock,mmio_lock;
#define mutex_lock(x) ((void)(x))
#define mutex_unlock(x) ((void)(x))
static int it87_h2ram_set_manual(struct it87_data*d,int n,u8 pwm){int b=it87_h2ram_vector_base(d,n); d->regs[b]=15;d->regs[b+4]=pwm;d->regs[it87_h2ram_private_temp(d,n)]=25;return 0;}
static int it87_h2ram_take_control(struct it87_data*d){return 0;}
static int it87_h2ram_release_control_if_idle(struct it87_data*d){return 0;}
static int it87_lock(struct it87_data*d){return 0;}
static void it87_unlock(struct it87_data*d){}
struct device {struct it87_data *data;};
struct attribute {umode_t mode; const char *name;};
struct device_attribute {
 struct attribute attr; ssize_t (*show)(struct device*,struct device_attribute*,char*);
 ssize_t (*store)(struct device*,struct device_attribute*,const char*,size_t);
};
struct sensor_device_attribute_2 {struct device_attribute dev_attr; int nr,index;};
struct kobject;
struct attribute_group {struct attribute **attrs;umode_t (*is_visible)(struct kobject*,struct attribute*,int);};
struct kobject {struct device *dev;};
#define container_of(ptr,type,member) ((type*)((char*)(ptr)-offsetof(type,member)))
#define to_sensor_dev_attr_2(x) container_of(x,struct sensor_device_attribute_2,dev_attr)
#define dev_get_drvdata(x) ((x)->data)
#define kobj_to_dev(x) ((x)->dev)
#define __ATTR(n,m,s,t) {.attr={.mode=m,.name=#n},.show=s,.store=t}
static int kstrtol(const char*buf,unsigned base,long*a){char *end;*a=strtol(buf,&end,base);return end==buf?-EINVAL:0;}
'''
tests=r'''
static struct it87_data d;
static void setup(int engine,int n) {
 memset(&d,0,sizeof(d));d.has_pwm=BIT(n);d.has_temp=63;d.pwm_num_temp_map=7;d.pwm_temp_map_mask=7;d.pwm_temp_map_shift=3;
 d.REG_PWM=IT87_REG_PWM;d.read=read_reg;d.write=write_reg;d.fail_reg=-1;d.pwm_override_mask=BIT(n);
 if(engine==CURVE_G2||engine==CURVE_G3){
  int b;d.h2ram_sf_gen=engine==CURVE_G2?IT87_H2RAM_SF_G2:IT87_H2RAM_SF_G3;
  b=it87_h2ram_vector_base(&d,n);d.h2ram_vector_saved[n]=true;d.h2ram_smartfan_orig_valid=true;d.h2ram_smartfan_orig=1;
  d.h2ram_curve_saved[n][0]=0;d.h2ram_curve_saved[n][1]=10;d.h2ram_curve_saved[n][2]=30;d.h2ram_curve_saved[n][3]=65;
  d.h2ram_curve_saved[n][4]=100;d.h2ram_pwm_mode[n]=0;d.pwm_override_duty[n]=255;d.regs[b]=15;d.regs[b+4]=255;
  d.regs[0x902]=30;d.regs[it87_h2ram_private_temp(&d,n)]=25;
 }else{
  int b=IT87_REG_AUTO_BASE[n];d.type=engine==CURVE_NATIVE_ADD?it8686:engine==CURVE_NATIVE_COORD?it8696:it8620;
  d.pwm_state_saved[n]=true;d.pwm_ctrl_saved[n]=0x80;d.pwm_duty_saved[n]=100;d.regs[IT87_REG_PWM_DUTY[n]]=255;
  d.regs[b]=10;d.regs[b+1]=30;d.regs[b+2]=65;d.regs[IT87_REG_FAN_MAIN_CTRL]=0xa0;d.fan_ctl_saved_bits=BIT(n);
 }
 assert(it87_curve_engine(&d,n)==engine);
}
static void set_points(int n,int count) {
 struct it87_curve_points*p=&d.curve_points[n];p->count=count;p->have_temp=p->have_pwm=GENMASK(count-1,0);
 p->temp[0]=30;p->pwm[0]=100;p->temp[1]=40;p->pwm[1]=140;p->temp[2]=50;p->pwm[2]=160;
}
static void test_sysfs(void) {
 char buf[32];
 struct device dev={.data=&d};
 setup(CURVE_NATIVE_COORD,0);
 assert(set_curve(&dev,&curve_pwm1_auto_start.dev_attr,"123",3)==3);
 assert(show_curve(&dev,&curve_pwm1_auto_start.dev_attr,buf)>0&&!strcmp(buf,"123\n"));
 assert(d.writes==0);
 assert(set_curve(&dev,&curve_pwm1_auto_channels_temp.dev_attr,"4",1)==1);
 assert(show_curve(&dev,&curve_pwm1_auto_source.dev_attr,buf)>0&&!strcmp(buf,"3\n"));
 assert(show_curve(&dev,&curve_pwm1_auto_channels_temp.dev_attr,buf)>0&&!strcmp(buf,"4\n"));
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_count.dev_attr,"1",1)==-EINVAL);
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_count.dev_attr,"11",2)==-EINVAL);
 d.pwm_override_mask=0;
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_count.dev_attr,"2",1)==-EBUSY);
 d.pwm_override_mask=1;
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_count.dev_attr,"2",1)==1);
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_point1_temp.dev_attr,"-1",2)==-EINVAL);
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_point1_pwm.dev_attr,"256",3)==-EINVAL);
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_point3_temp.dev_attr,"30000",5)==-EINVAL);
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_point1_temp.dev_attr,"30000",5)==5);
 assert(show_curve_point(&dev,&point_pwm1_auto_curve_point2_temp.dev_attr,buf)==-ENODATA);
 assert(it87_curve_commit(&d,0)==-EINVAL); assert(!d.writes);
 assert(set_curve_point(&dev,&point_pwm1_auto_curve_pending.dev_attr,"0",1)==1);
 assert(!d.curve_pending[0].count&&!d.curve_points[0].count);
 assert(show_curve(&dev,&curve_pwm1_auto_start.dev_attr,buf)>0&&!strcmp(buf,"100\n"));
 assert(!d.writes);
 setup(CURVE_NATIVE_ADD,0);
 assert(!it87_curve_put(&d,0,&d.curve_pending[0],CURVE_EXTRA+VECTOR_ENABLE,1));
 assert(!it87_curve_put(&d,0,&d.curve_pending[0],CURVE_EXTRA+VECTOR_SOURCE,2));
 assert(it87_curve_show_mask(&d,0,0)==5);
 assert(set_curve(&dev,&curve_pwm1_auto_channels_temp.dev_attr,"4",1)==-EOPNOTSUPP);
 setup(CURVE_G3,0);d.regs[0x904]=34;
 assert(set_curve(&dev,&curve_pwm1_auto_channels_temp.dev_attr,"256",3)==3);
 assert(show_curve(&dev,&curve_pwm1_auto_source.dev_attr,buf)>0&&!strcmp(buf,"3\n"));
 assert(show_curve(&dev,&curve_pwm1_auto_channels_temp.dev_attr,buf)>0&&!strcmp(buf,"256\n"));
 assert(!d.writes);
 puts("sysfs draft, discard, mask and readback checks passed");
}
static void test_visibility(int engine, int n, int cap) {
 struct device dev={.data=&d};
 struct kobject kobj={.dev=&dev};
 int points=0, controls=0, masks=0;
 setup(engine,n);
 for(int i=0;it87_group_curve.attrs[i];i++){
  struct attribute *a=it87_group_curve.attrs[i];
  struct sensor_device_attribute_2 *sa=to_sensor_dev_attr_2(
   container_of(a,struct device_attribute,attr));
  umode_t mode=it87_group_curve.is_visible(&kobj,a,i);
  if(sa->nr!=n){assert(!mode);continue;}
  if(sa->dev_attr.show==show_curve_point){
   if(sa->index>=POINT_FIRST){
    assert(mode==((sa->index-POINT_FIRST)/2<cap?0644:0));
    if(mode) points++;
   }else{
    assert(mode==(sa->index==POINT_MAX?0444:0644));
    controls++;
   }
  }else if(sa->index==CURVE_SOURCE_MASK){
   assert(mode==(engine==CURVE_NATIVE_ADD?0444:0644));
   masks++;
  }
 }
 assert(points==2*cap && controls==3 && masks==1);
 d.has_pwm=0;
 for(int i=0;it87_group_curve.attrs[i];i++)
  assert(!it87_group_curve.is_visible(&kobj,it87_group_curve.attrs[i],i));
 printf("engine %d channel %d coordinate visibility passed\n",engine,n+1);
}
static void test_engine(int engine,int n) {
 struct it87_curve_image candidate={};
 u8 before[4096];
 int attr=CURVE_EXTRA;
 setup(engine,n);
 assert(!it87_curve_put(&d,n,&d.curve_pending[n],CURVE_START_PWM,123));
 assert(d.writes==0);
 assert(it87_curve_get(&d,n,&d.curve_pending[n],CURVE_START_PWM)==123);
 assert(it87_curve_get(&d,n,&candidate,CURVE_START_PWM)==100);
 if(engine==CURVE_SINGLE){
  set_points(n,2);d.curve_points[n].temp[1]=65;d.curve_points[n].pwm[1]=255;
  /* Use an exactly representable slope for the single-ramp case. */
  d.curve_points[n].temp[0]=25;d.curve_points[n].pwm[0]=95;
 }else set_points(n,3);
 assert(!it87_curve_compile_points(&d,n,&candidate));
 assert(!it87_curve_validate(&d,n,&candidate));
 assert(it87_curve_get(&d,n,&candidate,CURVE_SLOPE)==32);
 if(engine==CURVE_NATIVE_ADD||engine==CURVE_G2){
  assert(it87_curve_get(&d,n,&candidate,attr+VECTOR_SLOPE)==16);
  assert(it87_curve_get(&d,n,&candidate,attr+VECTOR_NEGATIVE)==1);
  assert(it87_curve_get(&d,n,&candidate,attr+VECTOR_FIELDS+VECTOR_SLOPE)==16);
 }else if(engine!=CURVE_SINGLE) {
  assert(it87_curve_get(&d,n,&candidate,attr+VECTOR_PWM)==140);
  assert(it87_curve_get(&d,n,&candidate,attr+VECTOR_SLOPE)==16);
  assert(it87_curve_get(&d,n,&candidate,attr+VECTOR_FIELDS+VECTOR_SLOPE)==0);
 }
 memcpy(before,d.regs,sizeof(before));
 assert(d.writes==0);
 if(engine!=CURVE_G2&&engine!=CURVE_G3){
  d.fail_reg=IT87_REG_AUTO_BASE[n]+4;d.fail_count=1;
  assert(it87_curve_commit(&d,n)==-EIO);
  assert(d.pwm_override_mask & BIT(n));assert(d.curve_points[n].count);assert(!d.curve_recovery[n].count);
  assert(!memcmp(before,d.regs,sizeof(before)));
 }
 assert(!it87_curve_commit(&d,n));
 assert(!d.curve_pending[n].count&&!d.curve_points[n].count&&!(d.pwm_override_mask&BIT(n)));
 assert(it87_curve_get(&d,n,&candidate,CURVE_START_PWM)==(engine==CURVE_SINGLE?95:100));
 printf("engine %d channel %d stage/compile/commit passed\n",engine,n+1);
}
static void test_capacity(int engine,int n) {
 setup(engine,n);
 int cap=it87_curve_point_capacity(engine);
 struct it87_curve_points*p=&d.curve_points[n];
 p->count=cap;p->have_temp=p->have_pwm=GENMASK(cap-1,0);
 for(int i=0;i<cap;i++){p->temp[i]=20+5*i;p->pwm[i]=50+10*i;}
 assert(!it87_curve_commit(&d,n));assert(!d.curve_points[n].count);
 printf("engine %d channel %d maximum %d points passed\n",engine,n+1,cap);
}
int main(void){
 test_visibility(CURVE_SINGLE,0,2);
 test_visibility(CURVE_NATIVE_ADD,5,3);
 test_visibility(CURVE_NATIVE_COORD,5,10);
 test_visibility(CURVE_G2,2,4);
 test_visibility(CURVE_G3,6,10);
 test_engine(CURVE_SINGLE,0);test_engine(CURVE_NATIVE_ADD,0);test_engine(CURVE_NATIVE_COORD,0);test_engine(CURVE_G2,0);test_engine(CURVE_G3,0);test_engine(CURVE_G3,6);test_engine(CURVE_NATIVE_COORD,5);test_engine(CURVE_NATIVE_ADD,5);test_sysfs();test_capacity(CURVE_NATIVE_COORD,5);test_capacity(CURVE_G3,6);test_capacity(CURVE_G2,2);test_capacity(CURVE_NATIVE_ADD,5);
 setup(CURVE_NATIVE_COORD,0);assert(it87_curve_mask_to_source(&d,0,4)==2);assert(it87_curve_mask_to_source(&d,0,3)==-EINVAL);
 setup(CURVE_G3,6);assert(it87_curve_source_to_mask(&d,6,8)==BIT(14));assert(it87_curve_mask_to_source(&d,6,BIT(14))==8);assert(it87_curve_mask_to_source(&d,6,1)==-EINVAL);assert(it87_curve_source_to_mask(&d,6,15)==-ENODATA);
 set_points(6,3);d.curve_points[6].temp[2]=40;assert(it87_curve_commit(&d,6)==-EINVAL);assert(!d.writes);
 puts("source mask and invalid curve checks passed");
}
'''
with tempfile.TemporaryDirectory() as t:
    p=pathlib.Path(t)/'test.c'; p.write_text(pre+structs+mock+core+tests)
    # -Werror catches type/format/implicit-declaration errors, while suppressing
    # warnings caused solely by the test stubs and unused kernel entrypoints.
    flags = ['-std=gnu11', '-Wall', '-Wextra', '-Werror',
             '-Wno-unused-parameter', '-Wno-unused-function',
             '-Wno-unused-variable', '-Wno-sign-compare',
             '-Wno-missing-field-initializers', '-g']
    if args.sanitize:
        flags.extend(['-fsanitize=address,undefined', '-fno-sanitize-recover=all'])
    subprocess.run([*compiler, *flags, str(p), '-o', str(p.with_suffix(''))],
                   check=True)
    subprocess.run([str(p.with_suffix(''))],check=True,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=0'})
