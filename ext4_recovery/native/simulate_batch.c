/* Experimental batch relink, only for a private regular-file clone.
 * All selected old data blocks and inode identities are preflighted before
 * allocating any new metadata. Never use directly on a production image. */
#define _GNU_SOURCE
#include <ext2fs/ext2fs.h>
#include <ext2fs/ext3_extents.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <inttypes.h>
#include <unistd.h>
#include <sys/stat.h>
#include <string.h>
#define CK(x) do { errcode_t e=(x); if(e){fprintf(stderr,"%s: %ld (%s)\n",#x,(long)e,error_message(e)); return 1;} } while(0)
#define REQUIRE(x,msg) do { if(!(x)){fprintf(stderr,"%s\n",msg);return 1;} } while(0)
struct range { uint64_t l,p,n; unsigned u; };
struct item { unsigned ino,gen,count; uint64_t size,total; char name[1025]; struct range *r; };
static int hexval(char c){
 if(c>='0' && c<='9') return c-'0';
 if(c>='a' && c<='f') return c-'a'+10;
 return -1;
}
static int decode_path(const char *hex,char *out){
 size_t n=strlen(hex); if(!n || n%2 || n>2048)return 0;
 size_t start=0,depth=1;
 for(size_t i=0;i<n/2;i++){
  int a=hexval(hex[2*i]),b=hexval(hex[2*i+1]); if(a<0 || b<0)return 0;
  int c=a*16+b; if(c<32 || c==127)return 0;
  out[i]=(char)c;
  if(c=='/'){
   size_t len=i-start;
   if(!len || len>255 || (len==1 && out[start]=='.') || (len==2 && !memcmp(out+start,"..",2)) || ++depth>16)return 0;
   start=i+1;
  }
 }
 out[n/2]=0; size_t len=n/2-start;
 return len && len<=255 && strcmp(out+start,".") && strcmp(out+start,"..");
}
/* Resolve each component without following symlinks. Preflight can return
 * parent=0 for a missing directory. Only after global reservation create it. */
static int resolve_parent(ext2_filsys fs,const char *path,int create,ext2_ino_t *parent,const char **basename){
 ext2_ino_t dir=EXT2_ROOT_INO; const char *part=path,*slash;
 while((slash=strchr(part,'/'))!=NULL){
  char component[256]; size_t len=(size_t)(slash-part); REQUIRE(len && len<=255,"invalid directory component");
  memcpy(component,part,len); component[len]=0;
  ext2_ino_t next=0; errcode_t rc=ext2fs_lookup(fs,dir,component,(int)len,NULL,&next);
  if(rc==EXT2_ET_FILE_NOT_FOUND){
   if(!create){*parent=0; *basename=strrchr(path,'/')+1; return 0;}
   CK(ext2fs_mkdir(fs,dir,0,component)); CK(ext2fs_lookup(fs,dir,component,(int)len,NULL,&next));
  }else CK(rc);
  struct ext2_inode in; CK(ext2fs_read_inode(fs,next,&in));
  REQUIRE(LINUX_S_ISDIR(in.i_mode) && !(in.i_flags&EXT2_INDEX_FL) && in.i_links_count && !in.i_dtime && ext2fs_test_inode_bitmap2(fs->inode_map,next),"destination parent not a supported directory");
  dir=next; part=slash+1;
 }
 *parent=dir; *basename=part; return 0;
}
/* Count data AND external extent-tree blocks using the read-only iterator.
 * The extent tree root resides inside the inode and is not a disk block. */
static int count_mapping(ext2_filsys fs,blk64_t *block,e2_blkcnt_t logical,
                         blk64_t ref,int offset,void *private){
 (void)fs; (void)logical; (void)ref; (void)offset;
 if(*block) ++*(blk64_t*)private;
 return 0;
}
int main(int argc,char **argv){
 REQUIRE(argc==2,"expected private clone fd");
 char *end; long fd=strtol(argv[1],&end,10); struct stat st;
 REQUIRE(!*end && fd>=3 && fd<=INT32_MAX && !fstat((int)fd,&st) && S_ISREG(st.st_mode) && st.st_nlink==1,"private regular-file clone required");
 unsigned count; REQUIRE(scanf("%u",&count)==1 && count>0 && count<=1000,"invalid batch size");
 struct item *a=calloc(count,sizeof(*a)); REQUIRE(a,"allocation failed");
 uint64_t nranges=0;
 for(unsigned i=0;i<count;i++){
  struct item *x=&a[i];
  char hex[2049]; REQUIRE(scanf("%u %u %" SCNu64 " %u %2048s",&x->ino,&x->gen,&x->size,&x->count,hex)==5 && x->ino>=11 && x->gen && x->size && x->count<=100000,"invalid item header");
  REQUIRE(decode_path(hex,x->name),"invalid relative path");
  for(unsigned k=0;k<i;k++){
   REQUIRE(a[k].ino!=x->ino && strcmp(a[k].name,x->name),"duplicate name or inode");
   size_t al=strlen(a[k].name),xl=strlen(x->name);
   REQUIRE(!(al<xl && x->name[al]=='/' && !memcmp(a[k].name,x->name,al)) && !(xl<al && a[k].name[xl]=='/' && !memcmp(x->name,a[k].name,xl)),"file/directory destination conflict");
  }
  nranges+=x->count; REQUIRE(nranges<=100000,"batch extent limit");
  x->r=calloc(x->count?x->count:1,sizeof(*x->r)); REQUIRE(x->r,"allocation failed");
  for(unsigned j=0;j<x->count;j++) REQUIRE(scanf("%" SCNu64 " %" SCNu64 " %" SCNu64 " %u",&x->r[j].l,&x->r[j].p,&x->r[j].n,&x->r[j].u)==4,"invalid range");
 }
 char tail; REQUIRE(scanf(" %c",&tail)==EOF,"unexpected trailing data");
 char path[64]; snprintf(path,sizeof(path),"/proc/self/fd/%ld",fd);
 ext2_filsys fs; CK(ext2fs_open(path,EXT2_FLAG_RW|EXT2_FLAG_64BITS,0,0,unix_io_manager,&fs));
 REQUIRE((fs->super->s_state & EXT2_VALID_FS) && !(fs->super->s_state & EXT2_ERROR_FS) && !ext2fs_has_feature_journal_needs_recovery(fs->super),"unclean filesystem");
 CK(ext2fs_check_desc(fs)); CK(ext2fs_read_bitmaps(fs)); fs->umask=077;
 REQUIRE(EXT2FS_CLUSTER_RATIO(fs)==1,"cluster allocation not supported");
 uint64_t total=0,limit=ext2fs_blocks_count(fs->super);
 /* Check every item against the untouched clone first. */
 for(unsigned i=0;i<count;i++){
  struct item *x=&a[i]; struct ext2_inode in;
  REQUIRE(x->ino<=fs->super->s_inodes_count && !ext2fs_test_inode_bitmap2(fs->inode_map,x->ino),"historical inode no longer free");
  CK(ext2fs_read_inode(fs,x->ino,&in)); REQUIRE(in.i_generation==x->gen && in.i_dtime && !in.i_links_count,"historical inode identity mismatch");
  ext2_ino_t parent,existing; const char *base;
  REQUIRE(!resolve_parent(fs,x->name,0,&parent,&base),"destination parent preflight failed");
  if(parent){errcode_t rc=ext2fs_lookup(fs,parent,base,(int)strlen(base),NULL,&existing); REQUIRE(rc==EXT2_ET_FILE_NOT_FOUND,"destination exists or lookup failed");}
  uint64_t eof=(x->size-1)/fs->blocksize+1,prev=0;
  for(unsigned j=0;j<x->count;j++){
   struct range r=x->r[j]; REQUIRE(r.n && r.p>=fs->super->s_first_data_block && r.p<limit && r.n<=limit-r.p && r.l>=prev && r.l<eof && r.n<=eof-r.l && r.u<=1 && r.l<(UINT64_C(1)<<32) && r.n<=(UINT64_C(1)<<32)-r.l && r.p<(UINT64_C(1)<<48) && r.n<=(UINT64_C(1)<<48)-r.p,"invalid extent bounds");
   REQUIRE(r.n<=1048576-total,"prototype batch block limit exceeded"); total+=r.n; x->total+=r.n; prev=r.l+r.n;
   /* libext2fs returns 1 only for an entirely clear range, or an error code
    * for invalid bitmap geometry. Do not accept any other nonzero value. */
   REQUIRE(ext2fs_test_block_bitmap_range2(fs->block_map,r.p,(unsigned)r.n)==1,"candidate block allocated");
  }
 }
 /* Reserve ALL payloads before constructing ANY inode/extent or expanding dirs.
  * Overlap across or within candidates aborts the private clone. */
 for(unsigned i=0;i<count;i++){
  struct item *x=&a[i];
  for(unsigned j=0;j<x->count;j++){
   struct range r=x->r[j];
   REQUIRE(ext2fs_test_block_bitmap_range2(fs->block_map,r.p,(unsigned)r.n)==1,"candidate physical overlap");
   ext2fs_block_alloc_stats_range(fs,r.p,(blk_t)r.n,1);
  }
  /* Claim original free inode numbers rather than letting an earlier file
   * allocate an inode needed by another selected historical candidate. */
  ext2fs_inode_alloc_stats2(fs,x->ino,1,0);
 }
 for(unsigned i=0;i<count;i++){
  struct item *x=&a[i]; struct ext2_inode in={0};
  in.i_mode=0100600; in.i_links_count=1; in.i_generation=(x->gen==UINT32_MAX?1:x->gen+1); in.i_flags=EXT4_EXTENTS_FL;
  struct ext3_extent_header *h=(struct ext3_extent_header*)in.i_block; h->eh_magic=0xf30a; h->eh_max=4;
  CK(ext2fs_inode_size_set(fs,&in,x->size)); CK(ext2fs_iblk_set(fs,&in,x->total)); CK(ext2fs_write_new_inode(fs,x->ino,&in));
  ext2_extent_handle_t eh; CK(ext2fs_extent_open(fs,x->ino,&eh));
  /* Append complete extent records, not individual block mappings. The
   * preflight guaranteed ascending, nonoverlapping logical ranges. Keep
   * initialized/unwritten encoding limits distinct; libext2fs handles splits
   * and extent checksums. Seek back to the last inserted leaf before appending
   * so a tree split or parent repair cannot leave us at an internal node. */
  uint64_t last=0; int have_last=0;
  for(unsigned j=0;j<x->count;j++){
   struct range r=x->r[j]; uint64_t max=r.u?EXT_UNINIT_MAX_LEN:EXT_INIT_MAX_LEN;
   for(uint64_t k=0;k<r.n;){
    unsigned n=(unsigned)((r.n-k>max)?max:r.n-k);
    struct ext2fs_extent ex={.e_pblk=r.p+k,.e_lblk=r.l+k,.e_len=n,
       .e_flags=EXT2_EXTENT_FLAGS_LEAF|(r.u?EXT2_EXTENT_FLAGS_UNINIT:0)};
    if(have_last) CK(ext2fs_extent_goto(eh,last));
    CK(ext2fs_extent_insert(eh,have_last?EXT2_EXTENT_INSERT_AFTER:0,&ex));
    if(have_last) CK(ext2fs_extent_fix_parents(eh));
    last=r.l+k; have_last=1; k+=n;
   }
  }
  ext2fs_extent_free(eh); CK(ext2fs_read_inode(fs,x->ino,&in)); blk64_t mapped=0;
  CK(ext2fs_block_iterate3(fs,x->ino,BLOCK_FLAG_READ_ONLY,NULL,count_mapping,&mapped));
  REQUIRE(mapped>=x->total,"extent block accounting incomplete"); CK(ext2fs_iblk_set(fs,&in,mapped)); CK(ext2fs_write_inode(fs,x->ino,&in));
  ext2_ino_t parent; const char *base; REQUIRE(!resolve_parent(fs,x->name,1,&parent,&base) && parent,"cannot create destination parent");
  errcode_t rc=ext2fs_link(fs,parent,base,x->ino,EXT2_FT_REG_FILE);
  if(rc==EXT2_ET_DIR_NO_SPACE){CK(ext2fs_expand_dir(fs,parent)); rc=ext2fs_link(fs,parent,base,x->ino,EXT2_FT_REG_FILE);} CK(rc);
 }
 CK(ext2fs_calculate_summary_stats(fs,0)); CK(ext2fs_close(fs));
 for(unsigned i=0;i<count;i++){printf("%u\n",a[i].ino); free(a[i].r);} free(a); return 0;
}
