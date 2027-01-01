#!/usr/bin/env python3
"""Run the PWM regression and exercise vector sysfs helpers on mock registers.

Install beside test-pwm.py and pwm-profiles.csv.
Usage: python3 test-vector.py /path/to/it87.c --cc gcc --sanitize
No hardware accesses, module loading, or root privileges.
"""
import pathlib
import runpy
import shlex
import subprocess
import tempfile

# Reuse the existing PWM test's actual-source extractor and register backend.
qa = runpy.run_path(str(pathlib.Path(__file__).with_name("test-pwm.py")),
                    run_name="__main__")
source, function, args = (qa[n] for n in ("source", "function", "args"))
preamble = qa["preamble"]
has_staged = qa["has_staged"]
assert "has_temp;" in preamble, "Update the QA mock structure for has_temp"
defs = source[source.index("enum it87_curve_engine {"):
              source.index("/* Native additive engines")]
mock = r'''
typedef int8_t s8;
#define IT87_MIRROR_TEMP_FIRST NUM_TEMP
#define IT87_MIRROR_TEMP_COUNT 9
#define fallthrough __attribute__((fallthrough))
#define clamp_val(v,lo,hi) ((v)<(lo)?(lo):((v)>(hi)?(hi):(v)))
#define DIV_ROUND_CLOSEST(v,d) ((v)<0?((v)-(d)/2)/(d):((v)+(d)/2)/(d))
#define pr_err(...) fprintf(stderr,__VA_ARGS__)
#define IS_ERR(p) false
#define PTR_ERR(p) (-EIO)
static struct it87_data *it87_update_device(struct device *dev) { return dev->data; }
/* Replace transport only. The field packing, sysfs handlers, and
 * rollback logic below are extracted from the exact driver source. */
static int it87_curve_read(struct it87_data *d, u16 r) { return rd(d,r); }
static int it87_curve_write(struct it87_data *d, u16 r, u8 v) {
 int ret=rd(d,r);
 if(ret<0 || ret==v) return ret<0?ret:0;
 wr(d,r,v);
 ret=rd(d,r);
 return ret<0?ret:ret==v?0:-EIO;
}
'''
names = ("TEMP_TO_REG", "it87_native_additive", "it87_curve_engine",
         "it87_curve_part", "it87_curve_field", "it87_curve_read_auto",
         "it87_curve_temperature", "it87_curve_source", "it87_curve_read_field",
         "it87_curve_check_source", "it87_curve_edit_threshold",
         "it87_curve_write_field", "show_curve", "set_curve", "show_pwm")
if has_staged:
    # The field-level regression still uses the original independent fixtures.
    # Extract added staging/selector helpers in dependency order.
    names = ("TEMP_TO_REG", "it87_native_additive", "it87_curve_engine",
             "it87_curve_part", "it87_curve_field", "it87_curve_read_saved",
             "it87_curve_image_find", "it87_curve_image_set",
             "it87_curve_read_image", "it87_curve_read_auto",
             "it87_curve_stage_field", "it87_curve_temperature",
             "it87_curve_source", "it87_curve_read_field_image",
             "it87_curve_read_field", "it87_curve_check_source",
             "it87_curve_edit_threshold", "it87_curve_write_field",
             "it87_curve_get", "it87_curve_source_to_mask",
             "it87_curve_mask_to_source", "it87_curve_show_mask",
             "show_curve", "set_curve", "show_pwm")
tests = r'''
static ssize_t store(struct it87_data *d, int n, int a, long val) {
 struct device dev={d}; struct sensor_device_attribute_2 sa={{0},n,a};
 char buf[32]; snprintf(buf,sizeof(buf),"%ld",val);
 return set_curve(&dev,&sa.attr,buf,strlen(buf));
}
static long load(struct it87_data *d,int n,int a) {
 struct device dev={d}; struct sensor_device_attribute_2 sa={{0},n,a};
 char buf[64]; ssize_t r=show_curve(&dev,&sa.attr,buf);
 return r<0?r:strtol(buf,NULL,10);
}
/* Independently specified register/mask fixtures. */
static void part(struct it87_curve_field *f,int reg,int mask,int shift,int pos) {
 f->part[f->count++]=(struct it87_curve_part){reg,mask,shift,pos};
 f->max |= (mask>>shift)<<pos;
}
static struct it87_curve_field fixture(int e,int n,int a) {
 struct it87_curve_field f={0};
 const int main[]={0x60,0x68,0x70,0x78,0xa0,0xa8};
 const int ctrl[]={0x15,0x16,0x17,0x7f,0xa7,0xaf};
 const int g2[]={0x950,0x960,0x970};
 const int g3[]={0x950,0x980,0x9b0,0xc30,0xc60,0xc90,0xcc0};
 if(e==CURVE_NONE) return f;
 bool h=e==CURVE_G2||e==CURVE_G3;
 int b=0x210+16*n,d=0x310+16*n,m=h?(e==CURVE_G2?g2[n]:g3[n]):main[n];
 #define P(r,mask,shift,pos) part(&f,r,mask,shift,pos)
 #define BYTE(r) P(r,255,0,0)
 if(a==CURVE_SOURCE) { if(h) P(m,15,0,0); else P(ctrl[n],56,3,0); }
 else if(a>=CURVE_OFF&&a<=CURVE_START_PWM) BYTE(m+(a-CURVE_OFF)+h);
 else if(a==CURVE_SLOPE) {
  switch(e) {
   case CURVE_NATIVE_ADD:
#if HAS_STAGED
   case CURVE_SINGLE:
#endif
    P(m+4,127,0,0); break;
   case CURVE_NATIVE_COORD: P(m+4,255,0,3); P(b+12,112,4,0); break;
   case CURVE_G2: P(m+5,127,0,0); break;
   case CURVE_G3: BYTE(m+5); P(m+6,7,0,8); break;
  }
 } else if(a==CURVE_HYST||a==CURVE_OFF_HYST) {
  if(!h) P(m+5,31,0,0); else if(a==CURVE_HYST) P(m,240,4,0);
 } else if(a==CURVE_VECTOR_FULL) {
  if(e==CURVE_NATIVE_ADD) BYTE(b+12);
 } else {
  int i=(a-CURVE_EXTRA)/VECTOR_FIELDS,k=(a-CURVE_EXTRA)%VECTOR_FIELDS;
#if HAS_STAGED
  if(e==CURVE_SINGLE) return f;
#endif
  if(i>=((e==CURVE_NATIVE_ADD||e==CURVE_G2)?3:9)) return f;
  int r=b+i*4;
  if(e==CURVE_NATIVE_ADD) {
   switch(k) {
    case VECTOR_TEMP: BYTE(r);break;
    case VECTOR_SLOPE: P(r+1,127,0,0);break;
    case VECTOR_NEGATIVE: P(r+3,128,7,0);break;
    case VECTOR_ENABLE: P(r+1,128,7,0);break;
    case VECTOR_SOURCE: P(r+2,224,5,0);break;
    case VECTOR_HYST: P(r+2,31,0,0);break;
   }
  } else if(e==CURVE_NATIVE_COORD) {
   if(i<3) {
    switch(k) {
     case VECTOR_TEMP: BYTE(r);break;
     case VECTOR_SLOPE: P(r+1,255,0,3);P(r+2,7,0,0);break;
     case VECTOR_NEGATIVE: P(r+2,8,3,0);break;
     case VECTOR_ENABLE: P(r+2,128,7,0);break;
     case VECTOR_PWM: BYTE(r+3);break;
    }
   } else {
    int j=i-3, s=(j%2)*4;
    const int pwm[]={0x370,0x376,0x380,0x386,0x390,0x396};
    switch(k) {
     case VECTOR_TEMP: BYTE(d+2*j);break;
     case VECTOR_SLOPE: P(d+2*j+1,255,0,3);P(d+13+j/2,7<<s,s,0);break;
     case VECTOR_NEGATIVE: P(d+13+j/2,8<<s,s+3,0);break;
     case VECTOR_ENABLE: P(d+12,1<<j,j,0);break;
     case VECTOR_PWM: BYTE(pwm[n]+j);break;
    }
   }
  } else if(e==CURVE_G2) {
   r=m+6+2*i;
   if(k==VECTOR_TEMP) BYTE(r);
   if(k==VECTOR_SLOPE) P(r+1,127,0,0);
   if(k==VECTOR_NEGATIVE) P(r+1,128,7,0);
  } else {
   r=m+7+4*i;
   if(k==VECTOR_TEMP) BYTE(r);
   if(k==VECTOR_PWM) BYTE(r+1);
   if(k==VECTOR_SLOPE) { BYTE(r+2);P(r+3,7,0,8); }
   if(k==VECTOR_NEGATIVE) P(r+3,8,3,0);
  }
 }
 #undef BYTE
 #undef P
 return f;
}
static void configure(struct it87_data *d,int chip,int rev,int gen,int minor,int ext,int channels) {
 init(d); d->type=chip; d->revision=rev; d->has_pwm=(1<<channels)-1;
 d->has_temp=63; d->pwm_temp_map_shift=3; d->h2ram_sf_gen=gen; d->h2ram_g2_minor=minor;
 d->it57xx_version=ext; d->it57xx_fans=ext==1?2:ext==2?4:0;
 memset(d->regs,0xa5,sizeof(d->regs));
 for(int n=0;n<6;n++) d->regs[IT87_REG_PWM[n]]=0xa0;
 for(int n=0;n<9;n++) d->regs[0x902+n]=35;
 d->regs[IT87_SMARTFAN_ENABLE]=0xa1; d->regs[IT87_REG_FAN_MAIN_CTRL]=7;
 for(int n=0;n<channels;n++) d->h2ram_pwm_mode[n]=2;
}
static void check_profile(const char *name,int chip,int rev,int gen,int minor,int ext,int channels,int engine) {
 struct it87_data d;
 int checked=0,hidden=0;
 printf("RUN vector %s\n",name); fflush(stdout);
 for(int n=0;n<NUM_PWM;n++) for(int a=0;a<CURVE_EXTRA+10*VECTOR_FIELDS;a++) {
#if HAS_STAGED
  /* Standard mask semantics are covered in the abstraction regression. */
  if(a==CURVE_SOURCE_MASK) continue;
#endif
  configure(&d,chip,rev,gen,minor,ext,channels);
  struct it87_curve_field expected=fixture(n<channels?engine:CURVE_NONE,n,a),actual;
  assert(it87_curve_engine(&d,n)==(n<channels?engine:CURVE_NONE));
  int r=it87_curve_field(&d,n,a,&actual);
  if(!expected.count) {
   assert(r==-EOPNOTSUPP && store(&d,n,a,1)==-EOPNOTSUPP && load(&d,n,a)==-EOPNOTSUPP);
   assert(!d.writes); hidden++; continue;
  }
  assert(!r && actual.count==expected.count && actual.max==expected.max);
  for(int j=0;j<expected.count;j++) {
   struct it87_curve_part p=expected.part[j],q=actual.part[j];
   assert(p.reg==q.reg&&p.mask==q.mask&&p.shift==q.shift&&p.pos==q.pos);
  }
  bool temp=it87_curve_temperature(a),src=it87_curve_source(a);
  if(a==CURVE_OFF_HYST) d.regs[IT87_REG_AUTO_BASE[n]]=20;
  long values[]={temp?0:src?1:0,temp?41000:src?2:expected.max/2,temp?127000:src?6:expected.max};
  if(a==CURVE_OFF_HYST) {values[0]=-11000;values[1]=17000;values[2]=20000;}
  for(int k=0;k<3;k++) {
   long val=values[k], encoded=temp?val/1000:src?val-1:val;
   if(a==CURVE_OFF_HYST) encoded=20-val/1000;
   u8 want[sizeof(d.regs)]; memcpy(want,d.regs,sizeof(want));
   for(int j=0;j<expected.count;j++) {
    struct it87_curve_part p=expected.part[j];
    want[p.reg]=(want[p.reg]&~p.mask)|(((encoded>>p.pos)<<p.shift)&p.mask);
   }
   assert(store(&d,n,a,val)>0);
   assert(load(&d,n,a)==val);
   assert(!memcmp(want,d.regs,sizeof(want)));
  }
  unsigned before=d.writes;
  assert(store(&d,n,a,temp?128000:src?0:expected.max+1)==-EINVAL);
  d.pwm_override_mask=BIT(n);
  assert(store(&d,n,a,values[1])==-EBUSY);
  d.pwm_override_mask=0; d.suspend_defaults_restored=true;
  assert(store(&d,n,a,values[1])==-EBUSY);
  d.suspend_defaults_restored=false;
  if(src) {
   if(gen) d.regs[0x903]=127; else d.has_temp &=~BIT(1);
   assert(store(&d,n,a,2)==-ENODATA);
  }
  assert(d.writes==before);
  checked++;
 }
 printf("PASS vector %s: %d fields, %d unavailable fields\n",name,checked,hidden);
}
static void vector_faults(void) {
 struct it87_data d; u8 orig[sizeof(d.regs)];
 for(int e=0;e<3;e++) {
  configure(&d,e==0?it8696:e==1?it87952:it8688,1,e==1?3:0,0,0,e==1?3:6);
  int a=e==2?CURVE_EXTRA+2*VECTOR_FIELDS+VECTOR_TEMP:CURVE_SLOPE;
  struct it87_curve_field f; assert(!it87_curve_field(&d,0,a,&f));
  memcpy(orig,d.regs,sizeof(orig)); d.badwrite=f.part[f.count-1].reg; d.fail_once=1;
  assert(store(&d,0,a,e==2?42000:2047)==-EIO);
  assert(!memcmp(orig,d.regs,sizeof(orig)));
  d.badread=f.part[0].reg; unsigned count=d.writes;
  assert(load(&d,0,a)==-EIO && store(&d,0,a,e==2?42000:2047)==-EIO);
  assert(count==d.writes);
 }
 puts("PASS split slope and active native threshold failure rollback");
}
static long pwm_readback(struct it87_data *d,int n) {
 struct device dev={d}; struct sensor_device_attribute sa={{0},n};
 char buf[32]; it87_update_pwm_ctrl(d,n);
 ssize_t ret=show_pwm(&dev,&sa.attr,buf);
 return ret<0?ret:strtol(buf,NULL,10);
}
static void native_snapshot(void) {
 struct it87_data d;
 for(int j=0;j<2;j++) {
  configure(&d,it8688,j+1,0,0,0,6);
  for(int n=0;n<6;n++) {
   int a=CURVE_EXTRA+2*VECTOR_FIELDS+VECTOR_ENABLE;
   assert(store(&d,n,CURVE_START_PWM,110)>0 && store(&d,n,a,1)>0);
   assert(store(&d,n,CURVE_OFF,-12000)>0 && load(&d,n,CURVE_OFF)==-12000);
   assert(pwm_readback(&d,n)==-ENODATA);
   assert(mode(&d,n,1)>0 && duty(&d,n,64)>0);
   assert(pwm_readback(&d,n)==64);
   assert(load(&d,n,CURVE_START_PWM)==110 && load(&d,n,a)==1);
#if HAS_STAGED
   assert(store(&d,n,CURVE_START_PWM,90)>0 && load(&d,n,CURVE_START_PWM)==90);
   assert(pwm_readback(&d,n)==64);
   d.curve_pending[n].count=0; /* discard draft; check exact legacy restore */
#else
   assert(store(&d,n,CURVE_START_PWM,90)==-EBUSY);
#endif
   assert(mode(&d,n,0)>0 && pwm_readback(&d,n)==255);
   assert(load(&d,n,CURVE_START_PWM)==110 && load(&d,n,a)==1);
   assert(mode(&d,n,2)>0 && pwm_readback(&d,n)==-ENODATA);
   assert(load(&d,n,CURVE_START_PWM)==110 && load(&d,n,a)==1);
  }
 }
 puts("PASS native saved-curve readback, signed temperatures, and ENODATA");
}
static void vector_snapshot(void) {
 struct it87_data d;
 configure(&d,it87952,1,3,0,2,7);
 for(int n=0;n<7;n++) {
  assert(store(&d,n,CURVE_SOURCE,2)>0 && store(&d,n,CURVE_START_PWM,110)>0);
  assert(store(&d,n,CURVE_EXTRA+8*VECTOR_FIELDS+VECTOR_PWM,190)>0);
  assert(pwm_readback(&d,n)==(n<3?0xa5:-ENODATA));
  assert(mode(&d,n,1)>0 && duty(&d,n,64)>0);
  assert(pwm_readback(&d,n)==64);
  assert(load(&d,n,CURVE_SOURCE)==2 && load(&d,n,CURVE_START_PWM)==110);
  assert(load(&d,n,CURVE_EXTRA+8*VECTOR_FIELDS+VECTOR_PWM)==190);
#if HAS_STAGED
  assert(store(&d,n,CURVE_START_PWM,90)>0 && load(&d,n,CURVE_START_PWM)==90);
  assert(pwm_readback(&d,n)==64);
  d.curve_pending[n].count=0; /* actual commit/abort tested separately */
#else
  assert(store(&d,n,CURVE_START_PWM,90)==-EBUSY);
#endif
  assert(mode(&d,n,2)>0);
  assert(load(&d,n,CURVE_START_PWM)==110 && load(&d,n,CURVE_EXTRA+8*VECTOR_FIELDS+VECTOR_PWM)==190);
 }
 puts("PASS G3 and extension saved-curve readback during manual ownership");
}
int main(void) {
 check_profile("IT8686",it8686,0,0,0,0,6,CURVE_NATIVE_ADD);
 check_profile("IT8688 rev1",it8688,1,0,0,0,6,CURVE_NATIVE_ADD);
 check_profile("IT8688 rev2",it8688,2,0,0,0,6,CURVE_NATIVE_COORD);
 check_profile("IT8689",it8689,0,0,0,0,6,CURVE_NATIVE_COORD);
 check_profile("IT8696",it8696,0,0,0,0,6,CURVE_NATIVE_COORD);
 check_profile("IT8698",it8698,0,0,0,0,6,CURVE_NATIVE_COORD);
 check_profile("G2 v1",it8792,0,2,1,0,3,CURVE_G2);
 check_profile("G2 v3",it8792,0,2,3,0,3,CURVE_G2);
 check_profile("G2 v4",it8792,0,2,4,0,3,CURVE_G2);
 check_profile("G3",it87952,0,3,0,0,3,CURVE_G3);
 check_profile("G3 + IT57xx V1",it87952,0,3,0,1,5,CURVE_G3);
 check_profile("G3 + IT57xx V2",it87952,0,3,0,2,7,CURVE_G3);
#if HAS_STAGED
 check_profile("conventional single ramp",it8728,0,0,0,0,3,CURVE_SINGLE);
#else
 check_profile("legacy (no vectors)",it8728,0,0,0,0,3,CURVE_NONE);
#endif
 vector_faults(); native_snapshot(); vector_snapshot();
 puts("PASS: vector field mapping, sysfs handlers, ranges, source checks, reserved bits, ownership, and rollback");
 return 0;
}
'''
with tempfile.TemporaryDirectory() as tmp:
    path = pathlib.Path(tmp)
    (path / "vector.c").write_text(
        preamble + "\n" + "\n".join(function(n) for n in qa["names"])
        + defs + mock + "\n".join(function(n) for n in names)
        + "\n#define main original_pwm_main\n" + qa["tests"]
        + "\n#undef main\n" + tests)
    subprocess.run(shlex.split(args.cc) + ["-std=c11", "-Wall", "-Wextra",
        "-Wno-sign-compare", "-Werror", "-g"] + (["-fsanitize=undefined",
        "-fno-sanitize-recover=all"] if args.sanitize else []) +
        ["-o", str(path/"vector"), str(path/"vector.c")], check=True)
    subprocess.run([str(path/"vector")], check=True)
