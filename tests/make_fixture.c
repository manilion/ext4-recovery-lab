/* Test fixture only: create a NEW regular image with libext2fs, write then unlink
 * one synthetic file. Never run on an existing path or device. */
#include <ext2fs/ext2fs.h>
#include <ext2fs/ext3_extents.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#define CK(x) do { errcode_t e=(x); if(e){fprintf(stderr,"%s: %ld\n",#x,(long)e); return 1;} } while(0)
int main(int argc,char **argv){
 if(argc!=3 && argc!=4)return 2;
 int fd=open(argv[1],O_CREAT|O_EXCL|O_RDWR,0600); if(fd<0)return 2;
 if(ftruncate(fd,32*1024*1024)){close(fd);return 2;} close(fd);
 struct ext2_super_block s={0}; s.s_log_block_size=(argc==4 && !strcmp(argv[3],"bs1"))?0:(argc==4 && !strcmp(argv[3],"bs2"))?1:2; s.s_blocks_count=32768>>s.s_log_block_size; s.s_inodes_count=2048; s.s_inode_size=256; s.s_rev_level=1; s.s_first_ino=11;
 s.s_feature_incompat=EXT3_FEATURE_INCOMPAT_EXTENTS|EXT2_FEATURE_INCOMPAT_FILETYPE|EXT4_FEATURE_INCOMPAT_64BIT;
 s.s_feature_ro_compat=(argc==4 && !strcmp(argv[3],"legacy")?EXT4_FEATURE_RO_COMPAT_GDT_CSUM:EXT4_FEATURE_RO_COMPAT_METADATA_CSUM)|EXT2_FEATURE_RO_COMPAT_LARGE_FILE|EXT2_FEATURE_RO_COMPAT_SPARSE_SUPER;
 ext2_filsys fs; CK(ext2fs_initialize(argv[1],EXT2_FLAG_64BITS,&s,unix_io_manager,&fs));
 memset(fs->super->s_uuid,0x42,16); fs->super->s_checksum_type=1; ext2fs_init_csum_seed(fs);
 CK(ext2fs_allocate_tables(fs));
 CK(ext2fs_mkdir(fs,2,2,NULL));
 for(int i=1;i<11;i++) if(i!=2) ext2fs_inode_alloc_stats2(fs,i,1,0);
 if(argc==4 && !strcmp(argv[3],"internal")) CK(ext2fs_add_journal_inode(fs,1024,0));
 if(argc==4 && !strcmp(argv[3],"existingdir")) CK(ext2fs_mkdir(fs,2,0,"existing"));
 if(argc==4 && !strcmp(argv[3],"symlink")) CK(ext2fs_symlink(fs,2,0,"alias","/"));
 ext2_ino_t ino; CK(ext2fs_new_inode(fs,2,0100644,0,&ino)); ext2fs_inode_alloc_stats2(fs,ino,1,0);
 struct ext2_inode in={0}; in.i_mode=0100644; in.i_links_count=1; in.i_generation=12345; in.i_flags=EXT4_EXTENTS_FL;
 struct ext3_extent_header *h=(struct ext3_extent_header*)in.i_block; h->eh_magic=0xf30a; h->eh_max=4;
 CK(ext2fs_write_new_inode(fs,ino,&in)); CK(ext2fs_link(fs,2,"fixture.txt",ino,EXT2_FT_REG_FILE));
 ext2_file_t file; CK(ext2fs_file_open(fs,ino,EXT2_FILE_WRITE,&file)); char payload[6000]; memset(payload,'X',sizeof(payload)); unsigned int n=0;
 int batch=argc==4 && (!strcmp(argv[3],"batch") || !strcmp(argv[3],"batch-sparse"));
 int sparse=argc==4 && (!strcmp(argv[3],"sparse") || !strcmp(argv[3],"batch-sparse"));
 if(sparse){for(int i=0;i<6;i++){CK(ext2fs_file_llseek(file,i*2*4096,SEEK_SET,NULL)); CK(ext2fs_file_write(file,payload,4096,&n)); if(n!=4096)return 1;}}
 else {CK(ext2fs_file_write(file,payload,sizeof(payload),&n)); if(n!=sizeof(payload))return 1;}
 CK(ext2fs_file_close(file));
 ext2_ino_t second=0;
 if(batch){
  CK(ext2fs_new_inode(fs,2,0100644,0,&second)); ext2fs_inode_alloc_stats2(fs,second,1,0);
  struct ext2_inode second_in={0}; second_in.i_mode=0100644; second_in.i_links_count=1; second_in.i_generation=12346; second_in.i_flags=EXT4_EXTENTS_FL;
  struct ext3_extent_header *sh=(struct ext3_extent_header*)second_in.i_block; sh->eh_magic=0xf30a; sh->eh_max=4;
  CK(ext2fs_write_new_inode(fs,second,&second_in)); CK(ext2fs_link(fs,2,"second.txt",second,EXT2_FT_REG_FILE));
  CK(ext2fs_file_open(fs,second,EXT2_FILE_WRITE,&file)); memset(payload,'Y',sizeof(payload)); CK(ext2fs_file_write(file,payload,sizeof(payload),&n)); if(n!=sizeof(payload))return 1; CK(ext2fs_file_close(file));
  if((second-1)*fs->super->s_inode_size/fs->blocksize!=(ino-1)*fs->super->s_inode_size/fs->blocksize)return 1;
 }
 fs->super->s_state=EXT2_VALID_FS; ext2fs_mark_super_dirty(fs); CK(ext2fs_calculate_summary_stats(fs,0)); CK(ext2fs_flush(fs));
 // Save the actual pre-delete inode-table block via libext2fs I/O.
 blk64_t block=ext2fs_inode_table_loc(fs,0)+(ino-1)*fs->super->s_inode_size/fs->blocksize;
 char buf[4096]; CK(io_channel_read_blk64(fs->io,block,1,buf));
 int out=open(argv[2],O_CREAT|O_EXCL|O_WRONLY,0600); if(out<0)return 2; if(write(out,buf,fs->blocksize)!=fs->blocksize){close(out);return 2;}
 blk64_t child=0;
 int names=argc==4 && !strcmp(argv[3],"names");
 if(names){
  struct ext2_inode root; CK(ext2fs_read_inode(fs,2,&root));
  struct ext3_extent *ex=(struct ext3_extent*)(root.i_block+3);
  child=((blk64_t)ex->ee_start_hi<<32)|ex->ee_start;
  char dir[4096]; CK(io_channel_read_blk64(fs->io,child,1,dir));
  if(write(out,dir,sizeof(dir))!=sizeof(dir)){close(out);return 2;}
 }
 if(sparse){
  struct ext2_inode *old=(struct ext2_inode*)(buf+((ino-1)*fs->super->s_inode_size)%fs->blocksize);
  struct ext3_extent_header *hdr=(struct ext3_extent_header*)old->i_block;
  if(hdr->eh_depth!=1 || hdr->eh_entries!=1){close(out);return 1;}
  struct ext3_extent_idx *idx=(struct ext3_extent_idx*)(old->i_block+3);
  child=((blk64_t)idx->ei_leaf_hi<<32)|idx->ei_leaf;
  char node[4096]; CK(io_channel_read_blk64(fs->io,child,1,node));
  if(write(out,node,sizeof(node))!=sizeof(node)){close(out);return 2;}
 }
 close(out);
 if(argc==4 && !strcmp(argv[3],"keep")){CK(ext2fs_close(fs)); printf("%u %llu\n",ino,(unsigned long long)block); return 0;}
 CK(ext2fs_unlink(fs,2,"fixture.txt",ino,0)); CK(ext2fs_file_open(fs,ino,EXT2_FILE_WRITE,&file)); CK(ext2fs_file_set_size2(file,0)); CK(ext2fs_file_close(file));
 CK(ext2fs_read_inode(fs,ino,&in)); in.i_links_count=0; in.i_dtime=1700000100; CK(ext2fs_write_inode(fs,ino,&in)); ext2fs_inode_alloc_stats2(fs,ino,-1,0);
 if(argc==4 && !strcmp(argv[3],"used")){
  // Synthetic allocation-conflict test: mark first former data block allocated.
  struct ext2_inode *old=(struct ext2_inode*)(buf+((ino-1)*fs->super->s_inode_size)%fs->blocksize);
  struct ext3_extent *ex=(struct ext3_extent*)(old->i_block+3);
  blk64_t phys=((blk64_t)ex->ee_start_hi<<32)|ex->ee_start;
  ext2fs_block_alloc_stats2(fs,phys,1);
 }
 if(batch){
  CK(ext2fs_unlink(fs,2,"second.txt",second,0)); CK(ext2fs_file_open(fs,second,EXT2_FILE_WRITE,&file)); CK(ext2fs_file_set_size2(file,0)); CK(ext2fs_file_close(file));
  CK(ext2fs_read_inode(fs,second,&in)); in.i_links_count=0; in.i_dtime=1700000101; CK(ext2fs_write_inode(fs,second,&in)); ext2fs_inode_alloc_stats2(fs,second,-1,0);
 }
 CK(ext2fs_calculate_summary_stats(fs,0)); CK(ext2fs_close(fs)); if(batch)printf("%u %u %llu %llu\n",ino,second,(unsigned long long)block,(unsigned long long)child); else if(sparse||names)printf("%u %llu %llu\n",ino,(unsigned long long)block,(unsigned long long)child); else printf("%u %llu\n",ino,(unsigned long long)block); return 0;
}
