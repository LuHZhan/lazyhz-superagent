"""Fixed Python program sent to the task container; never executed on the host."""

# Linux directory descriptors prevent a project-controlled symlink from redirecting
# file tools. SA's actual read-only mount remains the enforcement boundary for exec.
FILE_PROGRAM = r'''
import hashlib, json, os, pathlib, stat, sys, uuid
def parent(root, relative, create=False):
    if not isinstance(relative,str) or not relative or '\\' in relative or '\x00' in relative:
        raise ValueError('需要仓库内的相对路径')
    p=pathlib.PurePosixPath(relative)
    if p.is_absolute() or any(x in ('..','.') for x in relative.split('/')):
        raise ValueError('路径不能越出仓库')
    if any(x.lower()=='.git' for x in p.parts):
        raise ValueError('文件工具不访问 Git 管理目录')
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for part in p.parts[:-1]:
            if create:
                try: os.mkdir(part,dir_fd=fd)
                except FileExistsError: pass
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd); fd=child
        return fd,p.parts[-1]
    except BaseException:
        os.close(fd); raise
def read(fd,name):
    file=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
    with os.fdopen(file,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>2*1024*1024:
            raise ValueError('只支持不超过 2 MiB 的普通文本文件')
        data=stream.read(2*1024*1024+1)
        if len(data)>2*1024*1024: raise ValueError('文件过大')
        return data.decode('utf-8'),info.st_mode
def run(data):
    fd,name=parent(data['root'],data['path'],data['op']=='patch' and data['old']=='')
    try:
        if data['op']=='read':
            text,_=read(fd,name); start=data['offset']; end=min(len(text),start+data['limit'])
            return {'path':data['path'],'text':text[start:end],'offset':start,
                'nextOffset':end if end<len(text) else None,'totalCharacters':len(text),'truncated':end<len(text)}
        old,new=data['old'],data['new']; mode=0o644
        if old=='':
            temporary='.sa-edit-'+uuid.uuid4().hex
            try:
                file=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode,dir_fd=fd)
                with os.fdopen(file,'wb') as stream:
                    stream.write(new.encode('utf-8')); stream.flush(); os.fsync(stream.fileno())
                # link publishes the complete file atomically and fails when the
                # destination already exists, including an existing symlink.
                os.link(temporary,name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
            finally:
                try: os.unlink(temporary,dir_fd=fd)
                except FileNotFoundError: pass
            updated=new
        else:
            text,mode=read(fd,name)
            if text.count(old)!=1: raise ValueError('old_text 必须在当前文件中唯一匹配')
            updated=text.replace(old,new,1)
            if len(updated.encode('utf-8'))>2*1024*1024: raise ValueError('修改后文件过大')
            temporary='.sa-edit-'+uuid.uuid4().hex
            try:
                file=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode&0o777,dir_fd=fd)
                with os.fdopen(file,'wb') as stream:
                    stream.write(updated.encode('utf-8')); stream.flush(); os.fsync(stream.fileno())
                # Detect concurrent changes before replacement. Task operations are
                # serialized by the executor; human debugging must acquire pause.
                current,_=read(fd,name)
                if current!=text: raise ValueError('文件在修改期间发生变化，请重新读取')
                os.replace(temporary,name,src_dir_fd=fd,dst_dir_fd=fd)
            finally:
                try: os.unlink(temporary,dir_fd=fd)
                except FileNotFoundError: pass
        return {'path':data['path'],'changed':True,'sha256':hashlib.sha256(updated.encode('utf-8')).hexdigest()}
    finally: os.close(fd)
try:
    data=json.load(sys.stdin)
    print(json.dumps({'ok':True,'result':run(data)},ensure_ascii=False))
except Exception as error:
    print(json.dumps({'ok':False,'error':str(error)},ensure_ascii=False)); sys.exit(2)
'''
